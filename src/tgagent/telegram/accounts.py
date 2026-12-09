"""Isolated multi-account lifecycle, bounded reconnect, pause, and quota supervisor (R09-R10)."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any

from tgagent.config.settings import ResolvedAccountProfile, Settings, normalize_account_id
from tgagent.errors import (
    AccountPausedError,
    ConfigError,
    PermissionDenied,
    TelegramCallError,
)
from tgagent.observability.logging import get_logger
from tgagent.risk import RiskTier
from tgagent.security.consent import ConsentStore
from tgagent.security.permissions import OperationRequest, PermissionEngine
from tgagent.storage.base import Storage
from tgagent.storage.models import AuditEntry
from tgagent.telegram.locks import AccountSessionLock

log = get_logger(__name__)


class AccountConnectionStatus(StrEnum):
    """Operational connection state for an account handle."""

    STOPPED = "stopped"
    CONNECTING = "connecting"
    HEALTHY = "healthy"
    DEGRADED = "degraded"
    PAUSED = "paused"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class ReconnectPolicy:
    """Bounded exponential backoff strictly honoring Telegram FLOOD_WAIT (no evasion)."""

    base_delay_seconds: float = 2.0
    max_delay_seconds: float = 300.0
    max_attempts: int = 5

    def compute_delay(self, *, attempt: int, retry_after: float | None = None) -> float:
        exponent = max(0, attempt - 1)
        scale = float(2**exponent)
        backoff = float(min(self.max_delay_seconds, self.base_delay_seconds * scale))
        if retry_after is not None and retry_after > 0:
            return float(max(backoff, float(retry_after)))
        return backoff

    def exhausted(self, attempts: int) -> bool:
        return attempts >= self.max_attempts


@dataclass(frozen=True, slots=True)
class AccountHealthSnapshot:
    """Redacted per-account status and quota view safe for CLI/API/Web serialization."""

    account_id: str
    enabled: bool
    manual_pause: bool
    pause_reason: str | None
    status: str
    lease_owner: str
    model_profile: str | None
    persona_id: str | None
    outbound_run_used: int
    outbound_run_limit: int
    outbound_hour_used: int
    outbound_hour_limit: int | None
    reconnect_attempt: int
    next_reconnect_at: str | None
    last_seen: str | None
    last_error: str | None
    lock_acquired: bool
    flood_wait_until: str | None
    phone_masked: str | None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _mask_phone(phone: str | None) -> str | None:
    if not phone:
        return None
    if len(phone) <= 4:
        return "***"
    return f"{phone[:3]}***{phone[-2:]}"


@dataclass(slots=True)
class AccountHandle:
    """Isolated runtime state, locks, permissions, scheduler lease, and health for one account."""

    profile: ResolvedAccountProfile
    lock: AccountSessionLock
    permissions: PermissionEngine
    reconnect: ReconnectPolicy
    lease_owner: str
    status: AccountConnectionStatus = AccountConnectionStatus.STOPPED
    manual_pause: bool = False
    pause_reason: str | None = None
    model_profile: str | None = None
    persona_id: str | None = None
    outbound_run_count: int = 0
    outbound_hour_timestamps: list[datetime] = field(default_factory=list)
    reconnect_attempt: int = 0
    next_reconnect_at: datetime | None = None
    last_seen: datetime | None = None
    last_error: str | None = None
    flood_wait_until: datetime | None = None

    def to_health_snapshot(self, *, now: datetime | None = None) -> AccountHealthSnapshot:
        current = now or datetime.now(UTC)
        cutoff = current - timedelta(hours=1)
        hour_count = sum(1 for ts in self.outbound_hour_timestamps if ts >= cutoff)
        return AccountHealthSnapshot(
            account_id=self.profile.account_id,
            enabled=self.profile.enabled,
            manual_pause=self.manual_pause,
            pause_reason=self.pause_reason,
            status=self.status.value,
            lease_owner=self.lease_owner,
            model_profile=self.model_profile,
            persona_id=self.persona_id,
            outbound_run_used=self.outbound_run_count,
            outbound_run_limit=self.permissions.settings.max_outbound_per_run,
            outbound_hour_used=hour_count,
            outbound_hour_limit=self.profile.max_outbound_per_hour,
            reconnect_attempt=self.reconnect_attempt,
            next_reconnect_at=(
                self.next_reconnect_at.isoformat() if self.next_reconnect_at else None
            ),
            last_seen=self.last_seen.isoformat() if self.last_seen else None,
            last_error=self.last_error,
            lock_acquired=self.lock.acquired,
            flood_wait_until=(self.flood_wait_until.isoformat() if self.flood_wait_until else None),
            phone_masked=_mask_phone(self.profile.telegram.phone),
        )


class AccountLifecycleManager:
    """Coordinates independent lifecycle, locks, quotas, pause, and reconnect per account."""

    def __init__(
        self,
        *,
        settings: Settings,
        storage: Storage | None = None,
        consent_store: ConsentStore | None = None,
        instance_prefix: str = "host",
    ) -> None:
        self._settings = settings
        self._storage = storage
        self._consent_store = consent_store
        self._instance_prefix = instance_prefix
        self._handles: dict[str, AccountHandle] = {}

        account_ids = (
            list(settings.accounts.keys()) if settings.accounts else [settings.active_account]
        )
        for aid in account_ids:
            resolved = settings.resolve_account(aid)
            perm_settings = settings.permissions.model_copy(
                update=(
                    {"max_outbound_per_run": resolved.max_outbound_per_run}
                    if resolved.max_outbound_per_run is not None
                    else {}
                )
            )
            self._handles[resolved.account_id] = AccountHandle(
                profile=resolved,
                lock=AccountSessionLock(resolved.lock_path, account_id=resolved.account_id),
                permissions=PermissionEngine(perm_settings),
                reconnect=ReconnectPolicy(
                    base_delay_seconds=resolved.reconnect_base_delay_seconds,
                    max_delay_seconds=resolved.reconnect_max_delay_seconds,
                    max_attempts=resolved.max_recovery_attempts,
                ),
                lease_owner=f"{instance_prefix}:{resolved.account_id}",
                manual_pause=resolved.manual_pause,
                status=(
                    AccountConnectionStatus.PAUSED
                    if resolved.manual_pause
                    else AccountConnectionStatus.STOPPED
                ),
                model_profile=resolved.model_profile,
                persona_id=resolved.persona_id,
            )

    def account_ids(self) -> list[str]:
        return list(self._handles.keys())

    def get_handle(self, account_id: str) -> AccountHandle:
        aid = normalize_account_id(account_id)
        if aid not in self._handles:
            raise ConfigError(f"Unknown account profile: {aid!r}")
        return self._handles[aid]

    async def start_account(self, account_id: str, *, now: datetime | None = None) -> AccountHandle:
        handle = self.get_handle(account_id)
        if not handle.profile.enabled:
            raise ConfigError(f"Account {handle.profile.account_id!r} is disabled.")
        handle.lock.acquire()
        current = now or datetime.now(UTC)
        handle.last_seen = current
        handle.status = (
            AccountConnectionStatus.PAUSED
            if handle.manual_pause
            else AccountConnectionStatus.HEALTHY
        )
        log.info(
            "account.started",
            account_id=handle.profile.account_id,
            status=handle.status.value,
            lease_owner=handle.lease_owner,
        )
        return handle

    async def stop_account(self, account_id: str) -> None:
        handle = self.get_handle(account_id)
        handle.lock.release()
        if not handle.manual_pause:
            handle.status = AccountConnectionStatus.STOPPED
        log.info("account.stopped", account_id=handle.profile.account_id)

    async def stop_all(self) -> None:
        for aid in list(self._handles):
            await self.stop_account(aid)

    async def pause_account(
        self,
        account_id: str,
        *,
        reason: str = "paused by owner",
        actor: str = "owner",
        now: datetime | None = None,
    ) -> AccountHandle:
        """Fail-closed pause for *account_id* only (R12); cancels queued work without touching siblings."""
        handle = self.get_handle(account_id)
        current = now or datetime.now(UTC)
        handle.manual_pause = True
        handle.pause_reason = reason
        handle.status = AccountConnectionStatus.PAUSED

        if self._storage is not None:
            aid = handle.profile.account_id
            for task in await self._storage.tasks.list_all(enabled_only=True, account_id=aid):
                await self._storage.tasks.cancel(
                    task.id, cancelled_by=actor, now=current, reason=reason
                )
            await self._storage.watches.disable_all(reason=reason, account_id=aid)
            for sub in await self._storage.subscriptions.list_all(
                enabled_only=True, account_id=aid
            ):
                sub.paused = True
                sub.pause_reason = reason
                sub.updated_at = current
                await self._storage.subscriptions.update(sub)
                await self._storage.notifications.cancel_for_subscription(
                    sub.id, reason=reason, now=current
                )
            await self._storage.audit.record(
                AuditEntry(
                    run_id=f"admin-{aid}",
                    account_id=aid,
                    timestamp=current,
                    method="account.pause",
                    risk="account_security",
                    decision="allow",
                    target=aid,
                    succeeded=True,
                )
            )

        log.warning("account.paused", account_id=handle.profile.account_id, reason=reason)
        return handle

    async def resume_account(
        self,
        account_id: str,
        *,
        actor: str = "owner",
        now: datetime | None = None,
    ) -> AccountHandle:
        """Clear manual pause on *account_id* and restore operational status."""
        handle = self.get_handle(account_id)
        current = now or datetime.now(UTC)
        handle.manual_pause = False
        handle.pause_reason = None
        handle.reconnect_attempt = 0
        handle.next_reconnect_at = None
        handle.last_error = None
        handle.status = (
            AccountConnectionStatus.HEALTHY
            if handle.lock.acquired
            else AccountConnectionStatus.STOPPED
        )
        if self._storage is not None:
            await self._storage.audit.record(
                AuditEntry(
                    run_id=f"admin-{handle.profile.account_id}",
                    account_id=handle.profile.account_id,
                    timestamp=current,
                    method="account.resume",
                    risk="account_security",
                    decision="allow",
                    target=handle.profile.account_id,
                    succeeded=True,
                    error=None,
                )
            )
        log.info("account.resumed", account_id=handle.profile.account_id, actor=actor)
        return handle

    def assign_profile(
        self,
        account_id: str,
        *,
        model_profile: str | None = None,
        persona_id: str | None = None,
    ) -> AccountHandle:
        """Assign an independent model profile or persona override to *account_id* (R09)."""
        handle = self.get_handle(account_id)
        if model_profile is not None:
            if model_profile not in self._settings.profiles:
                raise ConfigError(f"Unknown model profile: {model_profile!r}")
            if not self._settings.profiles[model_profile].enabled:
                raise ConfigError(f"Model profile {model_profile!r} is disabled.")
            handle.model_profile = model_profile
        if persona_id is not None:
            handle.persona_id = persona_id
        return handle

    async def authorize_outbound(
        self,
        account_id: str,
        request: OperationRequest,
        *,
        interactive: bool = False,
        now: datetime | None = None,
    ) -> None:
        """Enforce pause, FLOOD_WAIT cooldown, PermissionEngine, and isolated per-account quotas."""
        handle = self.get_handle(account_id)
        current = now or datetime.now(UTC)
        if handle.manual_pause or handle.status == AccountConnectionStatus.PAUSED:
            raise AccountPausedError(
                f"Account {handle.profile.account_id!r} is paused ({handle.pause_reason or 'manual'})."
            )
        if handle.flood_wait_until is not None and current < handle.flood_wait_until:
            remaining = (handle.flood_wait_until - current).total_seconds()
            raise TelegramCallError(
                f"Account {handle.profile.account_id!r} must honor Telegram FLOOD_WAIT ({remaining:.1f}s remaining).",
                method=request.method,
                retryable=True,
                retry_after=remaining,
            )

        res = handle.permissions.authorize(request, interactive=interactive)
        handle.permissions.enforce(request, res)

        hour_limit = handle.profile.max_outbound_per_hour
        if hour_limit is not None:
            cutoff = current - timedelta(hours=1)
            handle.outbound_hour_timestamps = [
                ts for ts in handle.outbound_hour_timestamps if ts >= cutoff
            ]
            if len(handle.outbound_hour_timestamps) >= hour_limit:
                raise PermissionDenied(
                    f"Account {handle.profile.account_id!r} exhausted hourly outbound quota ({hour_limit}).",
                    method=request.method,
                    risk="externally_visible",
                )
            handle.outbound_hour_timestamps.append(current)

        handle.permissions.note_outbound(res.risk)
        if res.risk.at_least(RiskTier.EXTERNALLY_VISIBLE):
            handle.outbound_run_count += 1

    def record_reconnect_failure(
        self,
        account_id: str,
        *,
        retry_after: float | None = None,
        error: str = "",
        now: datetime | None = None,
    ) -> float:
        """Record a connection error, honoring FLOOD_WAIT and bounding recovery attempts."""
        handle = self.get_handle(account_id)
        current = now or datetime.now(UTC)
        handle.reconnect_attempt += 1
        delay = handle.reconnect.compute_delay(
            attempt=handle.reconnect_attempt, retry_after=retry_after
        )
        handle.last_error = error or handle.last_error
        handle.next_reconnect_at = current + timedelta(seconds=delay)
        if retry_after is not None and retry_after > 0:
            handle.flood_wait_until = current + timedelta(seconds=float(retry_after))

        if handle.reconnect.exhausted(handle.reconnect_attempt):
            handle.status = AccountConnectionStatus.FAILED
        elif not handle.manual_pause:
            handle.status = AccountConnectionStatus.DEGRADED
        return delay

    def health_snapshot(self, *, now: datetime | None = None) -> dict[str, AccountHealthSnapshot]:
        """Return isolated redacted health views for all managed accounts."""
        current = now or datetime.now(UTC)
        return {
            aid: handle.to_health_snapshot(now=current) for aid, handle in self._handles.items()
        }
