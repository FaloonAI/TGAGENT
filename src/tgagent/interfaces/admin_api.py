"""Versioned local Admin API over ASGI 3.0 and loopback HTTP (ADR-N08).

Security invariants enforced by construction:
- Loopback bind by default (`127.0.0.1` / `::1`); remote bind requires explicit
  ``allow_remote=True`` and ``tls_enabled=True``.
- No wildcard CORS (``*`` is rejected at config validation time).
- Per-request server-side authentication (Bearer token or ``HttpOnly`` cookie session)
  and RBAC (`owner`, `operator`, `viewer`); invalid roles or scopes fail closed.
- CSRF verification (`X-CSRF-Token`) required on all cookie-authenticated mutations.
- Write-only secrets (never echoed in settings or audit responses).
- Mutations pass through :class:`~tgagent.security.permissions.PermissionEngine` and
  support ``Idempotency-Key`` deduplication.
- No direct raw MTProto / Telethon endpoints.
- Structured English error codes paired with localized messages (`ru` default).
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import ipaddress
import json
import mimetypes
import secrets
import socket
import ssl
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from http import HTTPStatus
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any, Literal
from urllib.parse import parse_qs

from tgagent.config.local import mask
from tgagent.config.policy import load_chat_overrides
from tgagent.config.settings import Settings
from tgagent.errors import ConfigError
from tgagent.interfaces.admin import RuntimeAdmin
from tgagent.interfaces.admin_i18n import (
    DEFAULT_ADMIN_LOCALE,
    AdminLocale,
    localize,
    normalize_admin_locale,
)
from tgagent.interfaces.admin_runs import AdminRunManager
from tgagent.observability.logging import get_logger
from tgagent.persona.models import PersonaPolicyError, PersonaProfile, PersonaStatus
from tgagent.plugins import (
    PluginError,
    PluginState,
    ensure_record,
    load_plugins,
    missing_requirements,
)
from tgagent.risk import PolicyDecision, RiskTier
from tgagent.scheduler.notifications import NotificationOutbox
from tgagent.security.consent import ConsentStore
from tgagent.security.permissions import OperationRequest, PermissionEngine
from tgagent.security.revocation import RevocationManager
from tgagent.storage.base import Storage
from tgagent.storage.models import (
    AuditEntry,
    EventSubscription,
    MemoryScope,
    NotificationState,
    ScheduledTask,
    ScheduleKind,
    TaskStatus,
    build_memory_scope_key,
)
from tgagent.telegram.accounts import AccountLifecycleManager

log = get_logger(__name__)

AdminRole = Literal["owner", "operator", "viewer"]
VALID_ADMIN_ROLES: frozenset[str] = frozenset({"owner", "operator", "viewer"})
_MUTATING_METHODS: frozenset[str] = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_SECRET_FIELD_NAMES: frozenset[str] = frozenset(
    {"api_key", "llm.api_key", "token", "secret", "password", "csrf_token", "session_id"}
)


def is_loopback_host(host: str) -> bool:
    """Return True if *host* resolves to a local loopback interface."""
    normalized = host.strip().lower()
    if normalized == "localhost":
        return True
    try:
        return ipaddress.ip_address(normalized).is_loopback
    except ValueError:
        return False


@dataclass(slots=True, frozen=True)
class AdminCredential:
    """Token-based local administrator credential."""

    token: str
    actor_id: str
    role: AdminRole
    locale: AdminLocale = DEFAULT_ADMIN_LOCALE
    allowed_scopes: tuple[str, ...] = ()


@dataclass(slots=True, frozen=True)
class AdminSession:
    """Cookie-backed administrator session bound to a CSRF token."""

    session_id: str
    actor_id: str
    role: AdminRole
    csrf_token: str
    locale: AdminLocale = DEFAULT_ADMIN_LOCALE
    allowed_scopes: tuple[str, ...] = ()


@dataclass(slots=True, frozen=True)
class AdminActor:
    """Authenticated caller identity resolved for a single request."""

    actor_id: str
    role: AdminRole
    locale: AdminLocale
    allowed_scopes: tuple[str, ...]
    auth_mode: Literal["bearer", "cookie"]


@dataclass(slots=True)
class PendingApproval:
    """Pending confirmation request exposed to the Admin API."""

    approval_id: str
    method: str
    target: str | None = None
    summary: str = ""
    status: Literal["pending", "approved", "denied"] = "pending"
    decided_by: str | None = None
    decided_at: datetime | None = None
    reason: str = ""
    run_id: str | None = None
    argument_digest: str = ""
    actor_id: str | None = None
    expires_at: datetime | None = None
    _event: asyncio.Event = field(default_factory=asyncio.Event, repr=False, compare=False)

    async def wait(self) -> None:
        """Wait until this approval is resolved."""
        await self._event.wait()

    def notify(self) -> None:
        """Wake any waiter when resolved."""
        self._event.set()


class AdminApprovalStore:
    """In-memory store for pending and resolved approval requests."""

    def __init__(self) -> None:
        self._items: dict[str, PendingApproval] = {}

    def add(
        self,
        *,
        approval_id: str,
        method: str,
        target: str | None = None,
        summary: str = "",
        run_id: str | None = None,
        argument_digest: str = "",
        actor_id: str | None = None,
        expires_at: datetime | None = None,
    ) -> PendingApproval:
        item = PendingApproval(
            approval_id=approval_id,
            method=method,
            target=target,
            summary=summary,
            run_id=run_id,
            argument_digest=argument_digest,
            actor_id=actor_id,
            expires_at=expires_at,
        )
        self._items[approval_id] = item
        return item

    def get(self, approval_id: str) -> PendingApproval | None:
        return self._items.get(approval_id)

    def resolve(
        self,
        approval_id: str,
        *,
        approved: bool,
        actor_id: str,
        reason: str = "",
    ) -> PendingApproval | None:
        item = self._items.get(approval_id)
        if item is None:
            return None
        item.status = "approved" if approved else "denied"
        item.decided_by = actor_id
        item.decided_at = datetime.now(UTC)
        item.reason = reason
        item.notify()
        return item

    def list_all(self) -> list[PendingApproval]:
        """Return all approval records in insertion order."""
        return list(self._items.values())


@dataclass(slots=True, frozen=True)
class _CachedMutation:
    payload_digest: str
    status_code: int
    body: dict[str, Any]


class IdempotencyStore:
    """Scoped idempotency cache keyed by `(actor_id, method, path, key)`."""

    def __init__(self, *, max_entries: int = 1024) -> None:
        self._max_entries = max_entries
        self._entries: dict[tuple[str, str, str, str], _CachedMutation] = {}

    def lookup(
        self,
        *,
        actor_id: str,
        method: str,
        path: str,
        key: str,
        payload_digest: str,
    ) -> tuple[bool, int, dict[str, Any] | None]:
        """Return `(conflict, status_code, cached_body)`."""
        cached = self._entries.get((actor_id, method, path, key))
        if cached is None:
            return False, 0, None
        if cached.payload_digest != payload_digest:
            return True, 409, None
        return False, cached.status_code, cached.body

    def store(
        self,
        *,
        actor_id: str,
        method: str,
        path: str,
        key: str,
        payload_digest: str,
        status_code: int,
        body: dict[str, Any],
    ) -> None:
        if len(self._entries) >= self._max_entries:
            oldest = next(iter(self._entries))
            self._entries.pop(oldest, None)
        self._entries[(actor_id, method, path, key)] = _CachedMutation(
            payload_digest=payload_digest,
            status_code=status_code,
            body=body,
        )


@dataclass(slots=True)
class AdminAPIConfig:
    """Validated network, CORS, and localization configuration for Admin API."""

    host: str = "127.0.0.1"
    port: int = 8420
    allowed_origins: tuple[str, ...] = ()
    allow_remote: bool = False
    tls_enabled: bool = False
    tls_cert_file: Path | None = None
    tls_key_file: Path | None = None
    web_dist_dir: Path | None = None
    default_locale: AdminLocale = DEFAULT_ADMIN_LOCALE
    cookie_name: str = "tgagent_admin_session"

    def __post_init__(self) -> None:
        if not is_loopback_host(self.host) and not (self.allow_remote and self.tls_enabled):
            raise ValueError(
                f"Non-loopback host {self.host!r} requires explicit allow_remote=True and tls_enabled=True"
            )
        for origin in self.allowed_origins:
            if origin.strip() == "*":
                raise ValueError("Wildcard CORS origin '*' is prohibited for Admin API")
        self.default_locale = normalize_admin_locale(self.default_locale)


@dataclass(slots=True)
class AdminAPIContext:
    """Subsystem dependencies wired into the Admin API."""

    storage: Storage | None = None
    settings: Settings | None = None
    admin: RuntimeAdmin | None = None
    permissions: PermissionEngine | None = None
    consent_store: ConsentStore | None = None
    revocation: RevocationManager | None = None
    outbox: NotificationOutbox | None = None
    approvals: AdminApprovalStore | None = None
    status_provider: Callable[[], dict[str, Any]] | None = None
    budget_provider: Callable[[], dict[str, Any]] | None = None
    stop_callback: Callable[[str], Awaitable[dict[str, Any]] | dict[str, Any]] | None = None
    runtime_locale: AdminLocale = DEFAULT_ADMIN_LOCALE
    account_manager: AccountLifecycleManager | None = None
    run_manager: AdminRunManager | None = None


class _APIError(Exception):
    """Structured HTTP error carrying an English code and HTTP status."""

    def __init__(
        self,
        status_code: int,
        code: str,
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(code)
        self.status_code = status_code
        self.code = code
        self.details = details or {}


def _redact_value(value: Any, secret_values: set[str]) -> Any:
    if isinstance(value, dict):
        redacted: dict[str, Any] = {}
        for k, v in value.items():
            key_str = str(k)
            if key_str.casefold() in _SECRET_FIELD_NAMES:
                redacted[key_str] = "***"
            else:
                redacted[key_str] = _redact_value(v, secret_values)
        return redacted
    if isinstance(value, list):
        return [_redact_value(item, secret_values) for item in value]
    if isinstance(value, str):
        out = value
        for secret in secret_values:
            if secret and secret in out:
                out = out.replace(secret, mask(secret))
        return out
    return value


def _hash_payload(raw_body: bytes) -> str:
    return hashlib.sha256(raw_body).hexdigest()


class AdminRouter:
    """Framework-agnostic ASGI 3.0 request router for `/api/v1/`."""

    def __init__(
        self,
        config: AdminAPIConfig,
        context: AdminAPIContext,
        *,
        credentials: list[AdminCredential] | None = None,
        sessions: list[AdminSession] | None = None,
        idempotency: IdempotencyStore | None = None,
    ) -> None:
        self.config = config
        self.context = context
        self._credentials = list(credentials or [])
        self._sessions = list(sessions or [])
        self._idempotency = idempotency or IdempotencyStore()
        self._known_secrets: set[str] = set()
        for cred in self._credentials:
            if cred.token:
                self._known_secrets.add(cred.token)
        cfg_settings = self._get_settings()
        if cfg_settings is not None:
            if cfg_settings.llm.api_key is not None:
                raw_key = cfg_settings.llm.api_key
                secret_text = (
                    raw_key.get_secret_value()
                    if hasattr(raw_key, "get_secret_value")
                    else str(raw_key)
                )
                if secret_text:
                    self._known_secrets.add(secret_text)
            for cfg in cfg_settings.accounts.values():
                api_hash = cfg.telegram.api_hash.get_secret_value()
                if api_hash:
                    self._known_secrets.add(api_hash)
                if cfg.telegram.proxy is not None:
                    proxy_val = cfg.telegram.proxy.get_secret_value()
                    if proxy_val:
                        self._known_secrets.add(proxy_val)
                if cfg.telegram.phone:
                    self._known_secrets.add(cfg.telegram.phone)

    def _get_settings(self) -> Settings | None:
        if self.context.settings is not None:
            return self.context.settings
        if self.context.admin is not None:
            return getattr(self.context.admin, "_settings", None)
        return None

    async def __call__(
        self,
        scope: dict[str, Any],
        receive: Callable[[], Awaitable[dict[str, Any]]],
        send: Callable[[dict[str, Any]], Awaitable[None]],
    ) -> None:
        if scope.get("type") != "http":
            return

        method = str(scope.get("method", "GET")).upper()
        path = str(scope.get("path", "/"))
        headers = self._parse_headers(scope.get("headers", []))
        query = parse_qs(bytes(scope.get("query_string", b"")).decode("utf-8", errors="replace"))
        raw_body = await self._read_body(receive)
        locale = self.context.runtime_locale

        try:
            if (
                method in ("GET", "HEAD")
                and not path.startswith("/api/")
                and self.config.web_dist_dir is not None
            ):
                await self._serve_static(send, method, path)
                return

            locale = self._resolve_locale(headers, query, default=self.context.runtime_locale)
            if method == "POST" and path == "/api/v1/auth/session":
                await self._handle_create_session(send, raw_body, headers, locale)
                return

            actor, session = self._authenticate(headers)
            if actor.role not in VALID_ADMIN_ROLES:
                raise _APIError(403, "invalid_role")

            locale = self._resolve_locale(headers, query, default=actor.locale)
            if method in _MUTATING_METHODS and actor.auth_mode == "cookie":
                csrf = headers.get("x-csrf-token", "")
                if session is None or not csrf or not hmac.compare_digest(csrf, session.csrf_token):
                    raise _APIError(403, "csrf_failed")

            idem_key = headers.get("idempotency-key")
            payload_digest = _hash_payload(raw_body)
            if method in _MUTATING_METHODS and idem_key:
                conflict, cached_status, cached_body = self._idempotency.lookup(
                    actor_id=actor.actor_id,
                    method=method,
                    path=path,
                    key=idem_key,
                    payload_digest=payload_digest,
                )
                if conflict:
                    raise _APIError(409, "idempotency_conflict")
                if cached_body is not None:
                    await self._send_json(send, cached_status, cached_body, headers)
                    return

            if method == "DELETE" and path == "/api/v1/auth/session":
                await self._handle_delete_session(send, session, headers, locale)
                return

            if method == "GET" and path.startswith("/api/v1/runs/") and path.endswith("/events"):
                run_id = path.removeprefix("/api/v1/runs/").removesuffix("/events")
                accept = headers.get("accept", "")
                fmt = query.get("format", [""])[0]
                if "text/event-stream" in accept and fmt != "json":
                    await self._stream_run_events(send, run_id, actor, headers)
                    return

            status_code, body = await self._dispatch(
                method, path, raw_body, actor, locale, query=query
            )
            if method in _MUTATING_METHODS and idem_key and status_code < 500:
                self._idempotency.store(
                    actor_id=actor.actor_id,
                    method=method,
                    path=path,
                    key=idem_key,
                    payload_digest=payload_digest,
                    status_code=status_code,
                    body=body,
                )
            await self._send_json(send, status_code, body, headers)
        except _APIError as exc:
            error_body = {
                "error": {
                    "code": exc.code,
                    "message": localize(exc.code, locale),
                    "details": exc.details,
                }
            }
            await self._send_json(send, exc.status_code, error_body, headers)
        except Exception as exc:  # noqa: BLE001 - API boundary must return structured JSON
            log.warning("admin_api_unhandled_error", path=path, error=type(exc).__name__)
            error_body = {
                "error": {
                    "code": "internal_error",
                    "message": localize("internal_error", locale),
                    "details": {},
                }
            }
            await self._send_json(send, 500, error_body, headers)

    @staticmethod
    def _parse_headers(raw_headers: list[tuple[bytes, bytes]]) -> dict[str, str]:
        parsed: dict[str, str] = {}
        for k, v in raw_headers:
            parsed[k.decode("latin-1").casefold()] = v.decode("latin-1")
        return parsed

    @staticmethod
    async def _read_body(receive: Callable[[], Awaitable[dict[str, Any]]]) -> bytes:
        chunks: list[bytes] = []
        while True:
            event = await receive()
            if event.get("type") == "http.disconnect":
                break
            chunk = event.get("body", b"")
            if chunk:
                chunks.append(bytes(chunk))
            if not event.get("more_body", False):
                break
        return b"".join(chunks)

    @staticmethod
    def _resolve_locale(
        headers: dict[str, str],
        query: dict[str, list[str]],
        *,
        default: AdminLocale,
    ) -> AdminLocale:
        explicit = headers.get("x-admin-locale")
        if explicit is None and "locale" in query and query["locale"]:
            explicit = query["locale"][0]
        if explicit is None:
            return default
        try:
            return normalize_admin_locale(explicit)
        except ValueError as exc:
            raise _APIError(400, "invalid_locale") from exc

    def _authenticate(self, headers: dict[str, str]) -> tuple[AdminActor, AdminSession | None]:
        auth_header = headers.get("authorization", "").strip()
        if auth_header:
            if not auth_header.lower().startswith("bearer "):
                raise _APIError(401, "invalid_credentials")
            token = auth_header[7:].strip()
            for cred in self._credentials:
                if hmac.compare_digest(token, cred.token):
                    return (
                        AdminActor(
                            actor_id=cred.actor_id,
                            role=cred.role,
                            locale=cred.locale,
                            allowed_scopes=cred.allowed_scopes,
                            auth_mode="bearer",
                        ),
                        None,
                    )
            raise _APIError(401, "invalid_credentials")

        cookie_header = headers.get("cookie", "")
        if cookie_header:
            jar = SimpleCookie()
            jar.load(cookie_header)
            morsel = jar.get(self.config.cookie_name)
            if morsel is not None:
                sess_id = morsel.value
                for sess in self._sessions:
                    if hmac.compare_digest(sess_id, sess.session_id):
                        return (
                            AdminActor(
                                actor_id=sess.actor_id,
                                role=sess.role,
                                locale=sess.locale,
                                allowed_scopes=sess.allowed_scopes,
                                auth_mode="cookie",
                            ),
                            sess,
                        )
                raise _APIError(401, "invalid_credentials")

        raise _APIError(401, "auth_required")

    @staticmethod
    def _require_role(actor: AdminActor, allowed: frozenset[AdminRole]) -> None:
        if actor.role not in allowed:
            raise _APIError(403, "forbidden")

    @staticmethod
    def _require_scope(actor: AdminActor, target_scope: str | None) -> None:
        if not actor.allowed_scopes:
            return
        if not target_scope or target_scope not in actor.allowed_scopes:
            raise _APIError(403, "invalid_scope")

    def _check_policy(self, method_key: str, *, target: str | None = None) -> None:
        if self.context.permissions is None:
            return
        result = self.context.permissions.authorize(
            OperationRequest(method=method_key, target=target),
            interactive=True,
        )
        if result.decision == PolicyDecision.DENY:
            raise _APIError(403, "policy_denied")

    @staticmethod
    def _parse_json(raw_body: bytes) -> dict[str, Any]:
        if not raw_body.strip():
            return {}
        try:
            data = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise _APIError(400, "validation_error") from exc
        if not isinstance(data, dict):
            raise _APIError(400, "validation_error")
        return data

    async def _record_audit(
        self,
        *,
        actor: AdminActor,
        tool_name: str,
        summary: dict[str, Any],
        succeeded: bool = True,
    ) -> None:
        if self.context.storage is None:
            return
        safe_summary = _redact_value(summary, self._known_secrets)
        await self.context.storage.audit.record(
            AuditEntry(
                run_id=f"admin:{actor.actor_id}",
                method=tool_name,
                argument_preview=json.dumps(safe_summary, ensure_ascii=False)[:240],
                succeeded=succeeded,
                origin="admin_api",
            )
        )

    async def _dispatch(
        self,
        method: str,
        path: str,
        raw_body: bytes,
        actor: AdminActor,
        locale: AdminLocale,
        *,
        query: dict[str, list[str]] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        if method == "GET" and path == "/api/v1/health":
            return 200, {"ok": True, "message": localize("health_ok", locale), "version": "v1"}

        if method == "GET" and path == "/api/v1/status":
            status_data = self.context.status_provider() if self.context.status_provider else {}
            return 200, {
                "ok": True,
                "message": localize("status_ok", locale),
                "actor": {"actor_id": actor.actor_id, "role": actor.role, "locale": locale},
                "status": status_data,
            }

        if method == "GET" and path == "/api/v1/audit":
            if self.context.storage is None:
                raise _APIError(503, "service_unavailable")
            entries = await self.context.storage.audit.list_recent(limit=100)
            items = [
                {
                    "id": e.id,
                    "timestamp": e.timestamp.isoformat(),
                    "run_id": e.run_id,
                    "method": e.method,
                    "argument_preview": _redact_value(e.argument_preview, self._known_secrets),
                    "succeeded": e.succeeded,
                    "origin": e.origin,
                }
                for e in entries
            ]
            return 200, {"items": items}

        if path == "/api/v1/settings":
            return await self._handle_settings(method, raw_body, actor, locale)

        if path == "/api/v1/profiles" or path.startswith("/api/v1/profiles/"):
            return await self._handle_profiles(method, path, raw_body, actor, locale)

        if path == "/api/v1/jobs" or path.startswith("/api/v1/jobs/"):
            return await self._handle_jobs(method, path, raw_body, actor, locale)

        if path == "/api/v1/subscriptions" or path.startswith("/api/v1/subscriptions/"):
            return await self._handle_subscriptions(method, path, raw_body, actor, locale)

        if path == "/api/v1/accounts" or path.startswith("/api/v1/accounts/"):
            return await self._handle_accounts(method, path, raw_body, actor, locale)

        if path == "/api/v1/runs" or path.startswith("/api/v1/runs/"):
            return await self._handle_runs(method, path, raw_body, actor, locale)

        if path == "/api/v1/conversations" or path.startswith("/api/v1/conversations/"):
            return await self._handle_conversations(method, path, actor)

        if method == "GET" and path == "/api/v1/approvals":
            return await self._handle_list_approvals(actor)

        if method == "GET" and path == "/api/v1/consent":
            return await self._handle_list_consent(actor)

        if method == "GET" and path == "/api/v1/budgets":
            return await self._handle_budgets()

        if path == "/api/v1/memory" or path.startswith("/api/v1/memory/"):
            return await self._handle_memory(method, path, raw_body, actor, locale, query=query)

        if path == "/api/v1/policy":
            return await self._handle_policy(method, raw_body, actor, locale)

        if path == "/api/v1/plugins" or path.startswith("/api/v1/plugins/"):
            return await self._handle_plugins(method, path, raw_body, actor, locale)

        if method == "GET" and path == "/api/v1/logs":
            return await self._handle_logs(actor, query=query)

        if path == "/api/v1/personas" or path.startswith("/api/v1/personas/"):
            return await self._handle_personas(method, path, raw_body, actor, locale, query=query)

        if method == "GET" and path == "/api/v1/notifications":
            return await self._handle_notifications(actor)

        if (
            method == "POST"
            and path.startswith("/api/v1/notifications/")
            and path.endswith("/reconcile")
        ):
            notif_id = path.removeprefix("/api/v1/notifications/").removesuffix("/reconcile")
            return await self._handle_reconcile_notification(notif_id, raw_body, actor, locale)

        if method == "POST" and path.startswith("/api/v1/approvals/"):
            return await self._handle_approval(path, raw_body, actor, locale)

        if method == "POST" and path.startswith("/api/v1/consent/") and path.endswith("/revoke"):
            consent_id = path.removeprefix("/api/v1/consent/").removesuffix("/revoke")
            return await self._handle_consent_revoke(consent_id, actor, locale)

        if method == "POST" and path == "/api/v1/stop":
            return await self._handle_stop(actor, locale)

        raise _APIError(404, "unsupported_endpoint")

    async def _handle_settings(
        self,
        method: str,
        raw_body: bytes,
        actor: AdminActor,
        locale: AdminLocale,
    ) -> tuple[int, dict[str, Any]]:
        if method == "GET":
            cfg_settings = self._get_settings()
            llm_info = (
                {
                    "provider": cfg_settings.llm.provider,
                    "model": cfg_settings.llm.model,
                    "base_url": cfg_settings.llm.base_url,
                    "api_key_set": bool(cfg_settings.llm.api_key),
                    "available_providers": [
                        "openai",
                        "anthropic",
                        "openai-compatible",
                        "ollama",
                    ],
                }
                if cfg_settings is not None
                else {}
            )
            return 200, {"locale": self.context.runtime_locale, "llm": llm_info}

        if method == "PATCH":
            self._require_role(actor, frozenset({"owner", "operator"}))
            body = self._parse_json(raw_body)
            if "role" in body or "auth" in body or "permissions_disabled" in body:
                raise _APIError(403, "forbidden")

            if "locale" in body:
                try:
                    new_loc = normalize_admin_locale(str(body["locale"]))
                except ValueError as exc:
                    raise _APIError(400, "invalid_locale") from exc
                self.context.runtime_locale = new_loc
                if self.context.admin is not None:
                    self.context.admin.set_locale(new_loc)
                if self.context.settings is not None:
                    self.context.settings.admin.locale = new_loc
                locale = new_loc

            if "llm" in body:
                self._require_role(actor, frozenset({"owner"}))
                self._check_policy("admin.settings.llm")
                if self.context.admin is None:
                    raise _APIError(503, "service_unavailable")
                llm_patch = body["llm"]
                if not isinstance(llm_patch, dict):
                    raise _APIError(400, "validation_error")
                for field_name in ("provider", "model", "base_url", "api_key"):
                    if field_name in llm_patch:
                        val = str(llm_patch[field_name])
                        if field_name == "api_key" and val:
                            self._known_secrets.add(val)
                        res = self.context.admin.llm(f"{field_name} {val}")
                        if not res.ok:
                            raise _APIError(400, "validation_error")

            cfg_settings = self._get_settings()
            await self._record_audit(actor=actor, tool_name="admin.settings.update", summary=body)
            return 200, {
                "ok": True,
                "message": localize("settings_updated", locale),
                "locale": self.context.runtime_locale,
                "api_key_set": bool(cfg_settings is not None and cfg_settings.llm.api_key),
            }

        raise _APIError(404, "unsupported_endpoint")

    async def _handle_profiles(
        self,
        method: str,
        path: str,
        raw_body: bytes,
        actor: AdminActor,
        locale: AdminLocale,
    ) -> tuple[int, dict[str, Any]]:
        if self.context.storage is None:
            raise _APIError(503, "service_unavailable")
        personas = self.context.storage.personas

        if method == "GET" and path == "/api/v1/profiles":
            profiles = await personas.list_profiles()
            return 200, {
                "items": [
                    {
                        "persona_id": p.persona_id,
                        "version": p.version,
                        "name": p.name,
                        "status": p.status.value,
                        "conversation_language": p.conversation_language,
                        "role_description": p.role_description,
                        "style_rules": p.style_rules,
                        "tone": p.tone,
                    }
                    for p in profiles
                ]
            }

        if path.startswith("/api/v1/profiles/"):
            persona_id = path.removeprefix("/api/v1/profiles/").strip("/")
            if not persona_id:
                raise _APIError(404, "not_found")
            if method == "PUT":
                self._require_role(actor, frozenset({"owner", "operator"}))
                self._check_policy("admin.profiles.write")
                body = self._parse_json(raw_body)
                prof_locale = body.get("locale", DEFAULT_ADMIN_LOCALE)
                try:
                    normalized_loc = normalize_admin_locale(str(prof_locale))
                except ValueError as exc:
                    raise _APIError(400, "invalid_locale") from exc
                existing = await personas.get_latest_profile(persona_id)
                next_ver = 1 if existing is None else existing.version + 1
                status = (
                    PersonaStatus.ACTIVE if bool(body.get("active", True)) else PersonaStatus.DRAFT
                )
                try:
                    profile = PersonaProfile(
                        persona_id=persona_id,
                        version=next_ver,
                        name=str(body.get("name", persona_id)),
                        role_description=str(
                            body.get("role_description", body.get("system_prompt", ""))
                        ),
                        style_rules=str(body.get("style_rules", "")),
                        tone=str(body.get("tone", "")),
                        conversation_language=normalized_loc,
                        status=status,
                        created_by=actor.actor_id,
                    )
                except PersonaPolicyError as exc:
                    raise _APIError(400, "validation_error", details={"reason": str(exc)}) from exc
                saved = await personas.save_profile(profile)
                await self._record_audit(
                    actor=actor,
                    tool_name="admin.profiles.save",
                    summary={"persona_id": persona_id, "version": saved.version},
                )
                return 200, {
                    "ok": True,
                    "message": localize("profile_saved", locale),
                    "profile": {
                        "persona_id": saved.persona_id,
                        "version": saved.version,
                        "name": saved.name,
                        "locale": saved.conversation_language,
                        "status": saved.status.value,
                    },
                }

            if method == "DELETE":
                self._require_role(actor, frozenset({"owner", "operator"}))
                self._check_policy("admin.profiles.delete")
                removed = await personas.remove_assignment(persona_id)
                await self._record_audit(
                    actor=actor,
                    tool_name="admin.profiles.delete",
                    summary={"scope_key": persona_id, "removed": removed},
                )
                return 200, {
                    "ok": True,
                    "removed": removed,
                    "message": localize("profile_deleted", locale),
                }

        raise _APIError(404, "unsupported_endpoint")

    async def _handle_jobs(
        self,
        method: str,
        path: str,
        raw_body: bytes,
        actor: AdminActor,
        locale: AdminLocale,
    ) -> tuple[int, dict[str, Any]]:
        if self.context.storage is None:
            raise _APIError(503, "service_unavailable")
        tasks = self.context.storage.tasks

        if method == "GET" and path == "/api/v1/jobs":
            items = await tasks.list_all()
            return 200, {
                "items": [
                    {
                        "task_id": t.id,
                        "name": t.name,
                        "enabled": t.enabled,
                        "scope_key": t.scope_key,
                        "status": t.last_status.value
                        if t.last_status
                        else TaskStatus.PENDING.value,
                    }
                    for t in items
                ]
            }

        if method == "POST" and path == "/api/v1/jobs":
            self._require_role(actor, frozenset({"owner", "operator"}))
            self._check_policy("admin.jobs.create")
            body = self._parse_json(raw_body)
            chat_id = str(body.get("chat_id", "")).strip() or None
            scope_key = str(body.get("scope_key", chat_id or "")).strip()
            self._require_scope(actor, scope_key or None)
            name = str(body.get("name", "")).strip()
            prompt = str(body.get("prompt", "")).strip()
            expr = str(body.get("schedule_expr", "")).strip()
            if not name or not prompt or not expr:
                raise _APIError(400, "validation_error")
            task = ScheduledTask(
                name=name,
                prompt=prompt,
                kind=ScheduleKind.CRON,
                expression=expr,
                owner=actor.actor_id,
                scope_key=scope_key,
                metadata={"chat_id": chat_id} if chat_id else {},
            )
            created = await tasks.create(task)
            await self._record_audit(
                actor=actor,
                tool_name="admin.jobs.create",
                summary={"task_id": created.id, "name": created.name},
            )
            return 201, {
                "ok": True,
                "message": localize("job_created", locale),
                "job": {"task_id": created.id, "name": created.name, "enabled": created.enabled},
            }

        if method == "POST" and path.endswith("/cancel"):
            self._require_role(actor, frozenset({"owner", "operator"}))
            self._check_policy("admin.jobs.cancel")
            job_id = path.removeprefix("/api/v1/jobs/").removesuffix("/cancel")
            existing_task = await tasks.get(job_id)
            if existing_task is None:
                raise _APIError(404, "not_found")
            self._require_scope(actor, existing_task.scope_key or None)
            cancelled = await tasks.cancel(
                job_id,
                cancelled_by=actor.actor_id,
                now=datetime.now(UTC),
                reason="admin_api_cancel",
            )
            return 200, {
                "ok": cancelled,
                "message": localize("job_cancelled", locale),
                "task_id": job_id,
            }

        if method == "DELETE" and path.startswith("/api/v1/jobs/"):
            self._require_role(actor, frozenset({"owner"}))
            self._check_policy("admin.jobs.delete")
            job_id = path.removeprefix("/api/v1/jobs/").strip("/")
            deleted = await tasks.delete(job_id)
            if not deleted:
                raise _APIError(404, "not_found")
            return 200, {"ok": True, "message": localize("job_deleted", locale)}

        raise _APIError(404, "unsupported_endpoint")

    async def _handle_subscriptions(
        self,
        method: str,
        path: str,
        raw_body: bytes,
        actor: AdminActor,
        locale: AdminLocale,
    ) -> tuple[int, dict[str, Any]]:
        if self.context.storage is None:
            raise _APIError(503, "service_unavailable")
        subs = self.context.storage.subscriptions

        if method == "GET" and path == "/api/v1/subscriptions":
            items = await subs.list_all()
            return 200, {
                "items": [
                    {
                        "subscription_id": s.id,
                        "scope_key": s.scope_key,
                        "chat_id": s.chat_id,
                        "enabled": s.enabled,
                        "paused": s.paused,
                    }
                    for s in items
                ]
            }

        if method == "POST" and path == "/api/v1/subscriptions":
            self._require_role(actor, frozenset({"owner", "operator"}))
            self._check_policy("admin.subscriptions.create")
            body = self._parse_json(raw_body)
            scope_key = str(body.get("scope_key", "")).strip()
            self._require_scope(actor, scope_key or None)
            try:
                chat_id = int(body.get("chat_id", 0))
            except (TypeError, ValueError) as exc:
                raise _APIError(400, "validation_error") from exc
            sub = EventSubscription(
                id=str(body["subscription_id"])
                if "subscription_id" in body
                else EventSubscription().id,
                scope_key=scope_key,
                chat_id=chat_id,
                owner=actor.actor_id,
                consent_ref=str(body["consent_ref"]) if body.get("consent_ref") else None,
                enabled=bool(body.get("enabled", False)),
            )
            created = await subs.create(sub)
            return 201, {
                "ok": True,
                "message": localize("subscription_created", locale),
                "subscription": {"subscription_id": created.id, "enabled": created.enabled},
            }

        if path.startswith("/api/v1/subscriptions/"):
            sub_id = path.removeprefix("/api/v1/subscriptions/").strip("/")
            existing = await subs.get(sub_id)
            if existing is None:
                raise _APIError(404, "not_found")
            self._require_scope(actor, existing.scope_key or None)

            if method == "PATCH":
                self._require_role(actor, frozenset({"owner", "operator"}))
                self._check_policy("admin.subscriptions.update")
                body = self._parse_json(raw_body)
                if "enabled" in body:
                    existing.enabled = bool(body["enabled"])
                if "paused" in body:
                    existing.paused = bool(body["paused"])
                existing.updated_at = datetime.now(UTC)
                await subs.update(existing)
                return 200, {
                    "ok": True,
                    "message": localize("subscription_updated", locale),
                    "subscription": {"subscription_id": existing.id, "paused": existing.paused},
                }

            if method == "DELETE":
                self._require_role(actor, frozenset({"owner"}))
                self._check_policy("admin.subscriptions.delete")
                existing.enabled = False
                existing.paused = True
                existing.pause_reason = "admin_deleted"
                existing.updated_at = datetime.now(UTC)
                await subs.update(existing)
                await self.context.storage.notifications.cancel_for_subscription(
                    existing.id,
                    reason="admin_deleted",
                    now=datetime.now(UTC),
                )
                return 200, {"ok": True, "message": localize("subscription_deleted", locale)}

        raise _APIError(404, "unsupported_endpoint")

    async def _handle_reconcile_notification(
        self,
        notif_id: str,
        raw_body: bytes,
        actor: AdminActor,
        locale: AdminLocale,
    ) -> tuple[int, dict[str, Any]]:
        self._require_role(actor, frozenset({"owner"}))
        self._check_policy("admin.notifications.reconcile")
        if self.context.outbox is None:
            raise _APIError(503, "service_unavailable")
        body = self._parse_json(raw_body)
        if "confirmed_sent" not in body:
            raise _APIError(400, "validation_error")
        try:
            updated = await self.context.outbox.reconcile_unknown(
                notif_id,
                resolved_sent=bool(body["confirmed_sent"]),
            )
        except KeyError as exc:
            raise _APIError(404, "not_found") from exc
        except ValueError as exc:
            raise _APIError(400, "validation_error", details={"reason": str(exc)}) from exc
        return 200, {
            "ok": True,
            "message": localize("notification_reconciled", locale),
            "notification": {"id": updated.id, "state": updated.state.value},
        }

    async def _handle_list_approvals(self, actor: AdminActor) -> tuple[int, dict[str, Any]]:
        if self.context.approvals is None:
            return 200, {"items": []}
        items = []
        for item in self.context.approvals.list_all():
            if actor.allowed_scopes and item.target and item.target not in actor.allowed_scopes:
                continue
            items.append(
                {
                    "approval_id": item.approval_id,
                    "method": item.method,
                    "target": item.target,
                    "summary": _redact_value(item.summary, self._known_secrets),
                    "status": item.status,
                    "decided_by": item.decided_by,
                    "decided_at": item.decided_at.isoformat() if item.decided_at else None,
                    "reason": _redact_value(item.reason, self._known_secrets),
                }
            )
        return 200, {"items": items}

    async def _handle_list_consent(self, actor: AdminActor) -> tuple[int, dict[str, Any]]:
        store = self.context.consent_store
        if store is None:
            return 200, {"items": []}
        list_fn = getattr(store, "list_all", None)
        records = list_fn() if callable(list_fn) else []
        items = []
        for rec in records:
            scope_key = getattr(rec.scope, "account_id", None) or getattr(
                rec.scope, "profile_id", None
            )
            if actor.allowed_scopes and scope_key and scope_key not in actor.allowed_scopes:
                continue
            items.append(
                {
                    "consent_id": rec.consent_id,
                    "subject": rec.subject,
                    "purposes": list(rec.purposes),
                    "active": rec.is_active(),
                    "granted_at": rec.granted_at.isoformat(),
                    "expires_at": rec.expires_at.isoformat() if rec.expires_at else None,
                    "revoked_at": rec.revoked_at.isoformat() if rec.revoked_at else None,
                    "scope": {
                        "actor_id": rec.scope.actor_id,
                        "chat_id": rec.scope.chat_id,
                        "purpose": rec.scope.purpose,
                        "profile_id": rec.scope.profile_id,
                        "account_id": rec.scope.account_id,
                    },
                }
            )
        return 200, {"items": items}

    async def _handle_budgets(self) -> tuple[int, dict[str, Any]]:
        if self.context.budget_provider is not None:
            data = self.context.budget_provider()
            return 200, _redact_value(data, self._known_secrets)
        cfg_settings = self._get_settings()
        llm_model = cfg_settings.llm.model if cfg_settings is not None else ""
        llm_provider = cfg_settings.llm.provider if cfg_settings is not None else ""
        return 200, {
            "provider": llm_provider,
            "model": llm_model,
            "profiles": [],
            "totals": {"requests": 0, "tokens_used": 0, "tokens_limit": 0},
        }

    @staticmethod
    def _parse_memory_scope(scope_key: str | None) -> MemoryScope:
        if not scope_key:
            return MemoryScope()
        parts: dict[str, str] = {}
        for chunk in scope_key.split("|"):
            if "=" in chunk:
                k, v = chunk.split("=", 1)
                parts[k.strip()] = v.strip()
        chat_raw = parts.get("chat")
        part_raw = parts.get("participant")
        return MemoryScope(
            profile_id=parts.get("profile", "default") or "default",
            account_id=parts.get("account", "default") or "default",
            chat_id=None if not chat_raw or chat_raw == "*" else chat_raw,
            participant_id=None if not part_raw or part_raw == "*" else part_raw,
        )

    async def _handle_memory(
        self,
        method: str,
        path: str,
        raw_body: bytes,
        actor: AdminActor,
        locale: AdminLocale,
        *,
        query: dict[str, list[str]] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        if self.context.storage is None:
            raise _APIError(503, "service_unavailable")

        if method == "GET" and path == "/api/v1/memory":
            facts = await self.context.storage.memory.list_all(limit=150)
            quarantined = await self.context.storage.memory.list_quarantined(limit=50)
            quarantined_keys = {(f.scope_key, f.key) for f in quarantined}
            items = []
            for fact in [*facts, *[q for q in quarantined if q not in facts]]:
                if actor.allowed_scopes and fact.scope_key not in actor.allowed_scopes:
                    continue
                items.append(
                    {
                        "key": fact.key,
                        "category": fact.category,
                        "scope_key": fact.scope_key,
                        "value": _redact_value(str(fact.value)[:240], self._known_secrets),
                        "quarantined": (fact.scope_key, fact.key) in quarantined_keys,
                        "updated_at": fact.updated_at.isoformat(),
                    }
                )
            return 200, {"items": items}

        if method == "DELETE" and path == "/api/v1/memory":
            self._require_role(actor, frozenset({"owner", "operator"}))
            self._check_policy("admin.memory.delete")
            key = (query or {}).get("key", [""])[0].strip()
            scope_key = (query or {}).get("scope", [""])[0].strip() or None
            if not key:
                raise _APIError(400, "validation_error", details={"field": "key"})
            if scope_key is not None:
                self._require_scope(actor, scope_key)
            scope = self._parse_memory_scope(scope_key)
            deleted = await self.context.storage.memory.delete(key, scope=scope)
            await self._record_audit(
                actor=actor,
                tool_name="admin.memory.delete",
                summary={"key": key, "scope_key": scope.scope_key, "deleted": deleted},
            )
            return 200, {
                "ok": True,
                "deleted": deleted,
                "message": localize("memory_deleted", locale),
            }

        if method == "POST" and path == "/api/v1/memory/summary/reset":
            self._require_role(actor, frozenset({"owner", "operator"}))
            self._check_policy("admin.memory.reset")
            body = self._parse_json(raw_body)
            scope_key = str(body.get("scope_key", "")).strip() or None
            if scope_key is not None:
                self._require_scope(actor, scope_key)
            scope = self._parse_memory_scope(scope_key)
            reset = await self.context.storage.memory.reset_summary(
                scope, reason=f"admin:{actor.actor_id}"
            )
            await self._record_audit(
                actor=actor,
                tool_name="admin.memory.reset_summary",
                summary={"scope_key": scope.scope_key, "reset": reset},
            )
            return 200, {
                "ok": True,
                "reset": reset,
                "message": localize("memory_summary_reset", locale),
            }

        raise _APIError(404, "unsupported_endpoint")

    async def _handle_policy(
        self,
        method: str,
        raw_body: bytes,
        actor: AdminActor,
        locale: AdminLocale,
    ) -> tuple[int, dict[str, Any]]:
        if self.context.permissions is None:
            raise _APIError(503, "service_unavailable")

        cfg_settings = self._get_settings()
        perm_settings = self.context.permissions.settings

        if method == "GET":
            chat_overrides = (
                load_chat_overrides(cfg_settings.data_dir) if cfg_settings is not None else {}
            )
            canonical_methods = sorted(
                {
                    "send_message",
                    "edit_message",
                    "delete_message",
                    "forward_messages",
                    "send_reaction",
                    "read_messages",
                    "get_dialogs",
                    "search_messages",
                    "get_chat_info",
                    "create_group",
                    "leave_chat",
                    "pin_message",
                    "schedule.create",
                    "subscribe.create",
                    *perm_settings.method_overrides.keys(),
                }
            )
            methods_payload = []
            for m in canonical_methods:
                exp = self.context.permissions.explain(m)
                methods_payload.append(
                    {
                        "method": m,
                        "risk": exp.risk.value,
                        "decision": exp.decision.value,
                        "source": ", ".join(exp.matched_overrides)
                        if exp.matched_overrides
                        else "tier_default",
                        "from_chat_override": m in chat_overrides,
                    }
                )
            return 200, {
                "read_only_mode": perm_settings.read_only_mode,
                "non_interactive_decision": perm_settings.non_interactive_decision.value,
                "defaults": {
                    tier.value: perm_settings.defaults.get(tier, PolicyDecision.DENY).value
                    for tier in RiskTier
                },
                "methods": methods_payload,
            }

        if method == "POST":
            self._require_role(actor, frozenset({"owner"}))
            self._check_policy("admin.policy.update")
            if self.context.admin is None:
                raise _APIError(503, "service_unavailable")
            body = self._parse_json(raw_body)
            target_method = str(body.get("method", "")).strip()
            decision_raw = str(body.get("decision", "")).strip().lower()
            if not target_method or decision_raw not in {"allow", "confirm", "deny", "reset"}:
                raise _APIError(400, "validation_error")

            cmd = (
                f"reset {target_method}"
                if decision_raw == "reset"
                else f"{decision_raw} {target_method}"
            )
            res = self.context.admin.policy(cmd)
            if not res.ok or res.message.startswith("❌"):
                raise _APIError(400, "policy_denied", details={"reason": res.message})

            await self._record_audit(
                actor=actor,
                tool_name="admin.policy.update",
                summary={"method": target_method, "decision": decision_raw},
            )
            msg_key = "policy_reset" if decision_raw == "reset" else "policy_updated"
            return 200, {
                "ok": True,
                "message": localize(msg_key, locale),
                "detail": res.message,
            }

        raise _APIError(404, "unsupported_endpoint")

    async def _handle_plugins(
        self,
        method: str,
        path: str,
        raw_body: bytes,
        actor: AdminActor,
        locale: AdminLocale,
    ) -> tuple[int, dict[str, Any]]:
        cfg_settings = self._get_settings()
        if cfg_settings is None:
            raise _APIError(503, "service_unavailable")

        if method == "GET" and path == "/api/v1/plugins":
            _tools, report = load_plugins(cfg_settings)
            items = []
            for entry in report:
                manifest = entry.manifest
                installed = entry.installed
                safe_config: list[dict[str, Any]] = []
                for key, val in sorted(installed.config.items()):
                    is_secret = any(
                        hint in key.lower() for hint in ("key", "token", "secret", "password")
                    )
                    safe_config.append(
                        {
                            "key": key,
                            "is_secret": is_secret,
                            "value_set": bool(val),
                            "value": "[REDACTED]" if is_secret else str(val),
                        }
                    )
                items.append(
                    {
                        "name": manifest.name,
                        "version": manifest.version,
                        "description": manifest.description,
                        "builtin": installed.builtin,
                        "source": "builtin" if installed.builtin else installed.source,
                        "enabled": installed.enabled,
                        "ok": entry.ok,
                        "error": entry.error or "",
                        "missing_requirements": missing_requirements(manifest),
                        "tools": [
                            {"name": t.name, "description": t.description} for t in entry.tools
                        ],
                        "config": safe_config,
                    }
                )
            return 200, {"items": items}

        if method == "POST" and path.startswith("/api/v1/plugins/"):
            self._require_role(actor, frozenset({"owner"}))
            if self.context.admin is None:
                raise _APIError(503, "service_unavailable")

            rest = path.removeprefix("/api/v1/plugins/")
            if rest.endswith("/toggle"):
                name = rest.removesuffix("/toggle").strip("/")
                self._check_policy("admin.plugins.toggle", target=name)
                body = self._parse_json(raw_body)
                if "enabled" not in body or not isinstance(body["enabled"], bool):
                    raise _APIError(400, "validation_error", details={"field": "enabled"})
                verb = "on" if body["enabled"] else "off"
                try:
                    res = await self.context.admin.plugins(f"{verb} {name}")
                except PluginError as exc:
                    raise _APIError(400, "validation_error", details={"reason": str(exc)}) from exc
                await self._record_audit(
                    actor=actor,
                    tool_name="admin.plugins.toggle",
                    summary={"plugin": name, "enabled": body["enabled"]},
                )
                return 200, {
                    "ok": res.ok,
                    "message": localize("plugin_updated", locale),
                    "detail": res.message,
                }

            if rest.endswith("/config"):
                name = rest.removesuffix("/config").strip("/")
                self._check_policy("admin.plugins.config", target=name)
                body = self._parse_json(raw_body)
                key = str(body.get("key", "")).strip()
                value = str(body.get("value", ""))
                if not key:
                    raise _APIError(400, "validation_error", details={"field": "key"})
                is_secret = any(
                    hint in key.lower() for hint in ("key", "token", "secret", "password")
                )
                if is_secret and value:
                    self._known_secrets.add(value)
                state = PluginState(cfg_settings.data_dir)
                ensure_record(state, name, settings=cfg_settings)
                res = await self.context.admin.plugins(f"set {name} {key} {value}")
                await self._record_audit(
                    actor=actor,
                    tool_name="admin.plugins.config",
                    summary={"plugin": name, "key": key, "value": value},
                )
                return 200, {
                    "ok": res.ok,
                    "message": localize("plugin_updated", locale),
                    "detail": res.message,
                }

        raise _APIError(404, "unsupported_endpoint")

    async def _handle_logs(
        self,
        actor: AdminActor,
        *,
        query: dict[str, list[str]] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        if self.context.storage is None:
            raise _APIError(503, "service_unavailable")

        limit_raw = (query or {}).get("limit", ["100"])[0]
        try:
            limit = max(1, min(300, int(limit_raw)))
        except ValueError:
            limit = 100
        only_errors = (query or {}).get("only_errors", ["false"])[0].lower() == "true"

        entries = await self.context.storage.audit.list_recent(limit=limit)
        items = []
        for e in entries:
            if only_errors and e.succeeded:
                continue
            items.append(
                {
                    "id": e.id,
                    "timestamp": e.timestamp.isoformat(),
                    "run_id": e.run_id,
                    "method": e.method,
                    "argument_preview": _redact_value(e.argument_preview, self._known_secrets),
                    "succeeded": e.succeeded,
                    "origin": e.origin,
                    "level": "info" if e.succeeded else "error",
                }
            )
        status_data = self.context.status_provider() if self.context.status_provider else {}
        return 200, {
            "items": items,
            "diagnostics": {
                "actor_id": actor.actor_id,
                "components": status_data.get("components", []),
                "mode": status_data.get("mode", "offline"),
                "connected": bool(status_data.get("connected", False)),
            },
        }

    async def _handle_personas(
        self,
        method: str,
        path: str,
        raw_body: bytes,
        actor: AdminActor,
        locale: AdminLocale,
        *,
        query: dict[str, list[str]] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        if self.context.storage is None:
            raise _APIError(503, "service_unavailable")
        personas = self.context.storage.personas

        if method == "GET" and path == "/api/v1/personas":
            profiles = await personas.list_profiles()
            persona_id = (query or {}).get("persona_id", [""])[0].strip()
            scope_key = (query or {}).get("scope", [""])[0].strip() or build_memory_scope_key()
            if not persona_id and profiles:
                persona_id = profiles[0].persona_id
            examples = (
                await personas.list_examples(persona_id, scope_key=scope_key, limit=50)
                if persona_id
                else []
            )
            return 200, {
                "profiles": [
                    {
                        "persona_id": p.persona_id,
                        "version": p.version,
                        "name": p.name,
                        "status": p.status.value,
                        "conversation_language": p.conversation_language,
                        "role_description": p.role_description,
                        "style_rules": p.style_rules,
                        "tone": p.tone,
                    }
                    for p in profiles
                ],
                "examples": [
                    {
                        "example_id": ex.example_id,
                        "persona_id": ex.persona_id,
                        "scope_key": ex.scope_key,
                        "user_input": _redact_value(ex.user_input, self._known_secrets),
                        "assistant_reply": _redact_value(ex.assistant_reply, self._known_secrets),
                        "source": ex.source.value,
                        "created_at": ex.created_at.isoformat(),
                    }
                    for ex in examples
                ],
                "scope_key": scope_key,
            }

        if method == "POST" and path.startswith("/api/v1/personas/") and path.endswith("/examples"):
            self._require_role(actor, frozenset({"owner", "operator"}))
            self._check_policy("admin.personas.example.add")
            if self.context.admin is None:
                raise _APIError(503, "service_unavailable")
            persona_id = path.removeprefix("/api/v1/personas/").removesuffix("/examples").strip("/")
            body = self._parse_json(raw_body)
            user_input = str(body.get("user_input", "")).strip()
            assistant_reply = str(body.get("assistant_reply", "")).strip()
            scope_key = str(body.get("scope_key", "")).strip() or build_memory_scope_key()
            if not persona_id or not user_input or not assistant_reply:
                raise _APIError(400, "validation_error")
            self._require_scope(actor, scope_key)
            example_id = str(body.get("example_id", "")).strip() or f"ex-{secrets.token_hex(6)}"
            res = await self.context.admin.add_persona_example(
                example_id=example_id,
                persona_id=persona_id,
                scope_key=scope_key,
                user_input=user_input,
                assistant_reply=assistant_reply,
            )
            await self._record_audit(
                actor=actor,
                tool_name="admin.personas.example.add",
                summary={"persona_id": persona_id, "example_id": example_id},
            )
            return 201, {
                "ok": res.ok,
                "example_id": example_id,
                "message": localize("persona_example_added", locale),
            }

        if method == "DELETE" and path.startswith("/api/v1/personas/examples/"):
            self._require_role(actor, frozenset({"owner", "operator"}))
            self._check_policy("admin.personas.example.remove")
            if self.context.admin is None:
                raise _APIError(503, "service_unavailable")
            example_id = path.removeprefix("/api/v1/personas/examples/").strip("/")
            if not example_id:
                raise _APIError(400, "validation_error")
            res = await self.context.admin.remove_persona_example(example_id=example_id)
            await self._record_audit(
                actor=actor,
                tool_name="admin.personas.example.remove",
                summary={"example_id": example_id, "removed": res.changed},
            )
            return 200, {
                "ok": True,
                "removed": res.changed,
                "message": localize("persona_example_removed", locale),
            }

        raise _APIError(404, "unsupported_endpoint")

    async def _handle_notifications(self, actor: AdminActor) -> tuple[int, dict[str, Any]]:
        if self.context.storage is None:
            raise _APIError(503, "service_unavailable")
        items = []
        seen: set[str] = set()
        for state in (
            NotificationState.UNKNOWN_EFFECT,
            NotificationState.FAILED,
            NotificationState.PENDING,
            NotificationState.SENDING,
            NotificationState.SENT,
        ):
            rows = await self.context.storage.notifications.list_by_state(state, limit=50)
            for notif in rows:
                if notif.id in seen:
                    continue
                if actor.allowed_scopes and notif.scope_key not in actor.allowed_scopes:
                    continue
                seen.add(notif.id)
                items.append(
                    {
                        "id": notif.id,
                        "state": notif.state.value,
                        "scope_key": notif.scope_key,
                        "title": _redact_value(notif.title_ru, self._known_secrets),
                        "summary": _redact_value(notif.body_ru[:240], self._known_secrets),
                        "created_at": notif.created_at.isoformat(),
                    }
                )
        return 200, {"items": items}

    async def _handle_approval(
        self,
        path: str,
        raw_body: bytes,
        actor: AdminActor,
        locale: AdminLocale,
    ) -> tuple[int, dict[str, Any]]:
        self._require_role(actor, frozenset({"owner", "operator"}))
        if self.context.approvals is None:
            raise _APIError(503, "service_unavailable")

        if path.endswith("/approve"):
            approval_id = path.removeprefix("/api/v1/approvals/").removesuffix("/approve")
            approved = True
            msg_code = "approval_approved"
            self._check_policy("admin.approvals.approve")
        elif path.endswith("/deny"):
            approval_id = path.removeprefix("/api/v1/approvals/").removesuffix("/deny")
            approved = False
            msg_code = "approval_denied"
            self._check_policy("admin.approvals.deny")
        else:
            raise _APIError(404, "unsupported_endpoint")

        existing = self.context.approvals.get(approval_id)
        if existing is None:
            raise _APIError(404, "not_found")
        self._require_scope(actor, existing.target)
        body = self._parse_json(raw_body)
        resolved = self.context.approvals.resolve(
            approval_id,
            approved=approved,
            actor_id=actor.actor_id,
            reason=str(body.get("reason", "")),
        )
        assert resolved is not None
        await self._record_audit(
            actor=actor,
            tool_name="admin.approval.resolve",
            summary={"approval_id": approval_id, "status": resolved.status},
        )
        return 200, {
            "ok": True,
            "message": localize(msg_code, locale),
            "approval": {
                "approval_id": resolved.approval_id,
                "status": resolved.status,
                "decided_by": resolved.decided_by,
            },
        }

    async def _handle_consent_revoke(
        self,
        consent_id: str,
        actor: AdminActor,
        locale: AdminLocale,
    ) -> tuple[int, dict[str, Any]]:
        self._require_role(actor, frozenset({"owner"}))
        self._check_policy("admin.consent.revoke")
        if self.context.revocation is None:
            raise _APIError(503, "service_unavailable")
        result = await self.context.revocation.revoke(consent_id)
        await self._record_audit(
            actor=actor,
            tool_name="admin.consent.revoke",
            summary={"consent_id": consent_id, "revoked": result.consent_revoked},
        )
        return 200, {
            "ok": True,
            "message": localize("consent_revoked", locale),
            "revocation": {
                "consent_revoked": result.consent_revoked,
                "tasks_disabled": result.tasks_disabled,
                "watches_disabled": result.watches_disabled,
            },
        }

    async def _handle_accounts(
        self,
        method: str,
        path: str,
        raw_body: bytes,
        actor: AdminActor,
        locale: AdminLocale,
    ) -> tuple[int, dict[str, Any]]:
        manager = self.context.account_manager
        if manager is None:
            raise _APIError(503, "service_unavailable")

        if method == "GET" and path == "/api/v1/accounts":
            snaps = manager.health_snapshot()
            items = [
                _redact_value(snap.to_dict(), self._known_secrets)
                for aid, snap in snaps.items()
                if not actor.allowed_scopes
                or aid in actor.allowed_scopes
                or f"account={aid}" in actor.allowed_scopes
            ]
            return 200, {"items": items}

        suffix = path.removeprefix("/api/v1/accounts/")
        if method == "POST" and suffix.endswith("/pause"):
            account_id = suffix.removesuffix("/pause")
            self._require_role(actor, frozenset({"owner", "operator"}))
            self._require_scope(actor, account_id)
            self._check_policy("admin.accounts.pause", target=account_id)
            body = self._parse_json(raw_body)
            reason = str(body.get("reason") or "admin api pause")
            try:
                handle = await manager.pause_account(
                    account_id, reason=reason, actor=actor.actor_id
                )
            except ConfigError as exc:
                raise _APIError(404, "not_found") from exc
            await self._record_audit(
                actor=actor,
                tool_name="admin.accounts.pause",
                summary={"account_id": handle.profile.account_id, "reason": reason},
            )
            return 200, {
                "ok": True,
                "message": localize("account_paused", locale, account_id=handle.profile.account_id),
                "account": _redact_value(
                    handle.to_health_snapshot().to_dict(), self._known_secrets
                ),
            }

        if method == "POST" and suffix.endswith("/resume"):
            account_id = suffix.removesuffix("/resume")
            self._require_role(actor, frozenset({"owner", "operator"}))
            self._require_scope(actor, account_id)
            self._check_policy("admin.accounts.resume", target=account_id)
            try:
                handle = await manager.resume_account(account_id, actor=actor.actor_id)
            except ConfigError as exc:
                raise _APIError(404, "not_found") from exc
            await self._record_audit(
                actor=actor,
                tool_name="admin.accounts.resume",
                summary={"account_id": handle.profile.account_id},
            )
            return 200, {
                "ok": True,
                "message": localize(
                    "account_resumed", locale, account_id=handle.profile.account_id
                ),
                "account": _redact_value(
                    handle.to_health_snapshot().to_dict(), self._known_secrets
                ),
            }

        if method == "PATCH" and "/" not in suffix and suffix:
            account_id = suffix
            self._require_role(actor, frozenset({"owner"}))
            self._require_scope(actor, account_id)
            self._check_policy("admin.accounts.update", target=account_id)
            body = self._parse_json(raw_body)
            model_profile = body.get("model_profile")
            persona_id = body.get("persona_id")
            try:
                handle = manager.assign_profile(
                    account_id,
                    model_profile=str(model_profile) if model_profile is not None else None,
                    persona_id=str(persona_id) if persona_id is not None else None,
                )
            except ConfigError as exc:
                raise _APIError(400, "validation_error") from exc
            await self._record_audit(
                actor=actor,
                tool_name="admin.accounts.update",
                summary={
                    "account_id": handle.profile.account_id,
                    "model_profile": handle.model_profile,
                    "persona_id": handle.persona_id,
                },
            )
            return 200, {
                "ok": True,
                "message": localize(
                    "account_updated", locale, account_id=handle.profile.account_id
                ),
                "account": _redact_value(
                    handle.to_health_snapshot().to_dict(), self._known_secrets
                ),
            }

        raise _APIError(404, "unsupported_endpoint")

    async def _handle_stop(
        self, actor: AdminActor, locale: AdminLocale
    ) -> tuple[int, dict[str, Any]]:
        self._require_role(actor, frozenset({"owner", "operator"}))
        self._check_policy("admin.stop")
        if self.context.permissions is not None:
            self.context.permissions.halt(f"Halted by admin API stop ({actor.actor_id}).")
        tasks_stopped = 0
        subs_paused = 0
        now = datetime.now(UTC)
        if self.context.storage is not None:
            for task in await self.context.storage.tasks.list_all(enabled_only=True):
                if not actor.allowed_scopes or task.scope_key in actor.allowed_scopes:
                    await self.context.storage.tasks.cancel(
                        task.id,
                        cancelled_by=actor.actor_id,
                        now=now,
                        reason="admin_emergency_stop",
                    )
                    tasks_stopped += 1
            for sub in await self.context.storage.subscriptions.list_all(enabled_only=True):
                if not actor.allowed_scopes or sub.scope_key in actor.allowed_scopes:
                    sub.paused = True
                    sub.enabled = False
                    sub.pause_reason = "admin_emergency_stop"
                    sub.updated_at = now
                    await self.context.storage.subscriptions.update(sub)
                    await self.context.storage.notifications.cancel_for_subscription(
                        sub.id,
                        reason="admin_emergency_stop",
                        now=now,
                    )
                    subs_paused += 1
        extra: dict[str, Any] = {}
        if self.context.stop_callback is not None:
            cb_res = self.context.stop_callback(actor.actor_id)
            if isinstance(cb_res, Awaitable):
                extra = await cb_res
            else:
                extra = cb_res
        await self._record_audit(
            actor=actor,
            tool_name="admin.stop",
            summary={"tasks_stopped": tasks_stopped, "subs_paused": subs_paused},
        )
        return 200, {
            "ok": True,
            "stopped": True,
            "message": localize("emergency_stopped", locale),
            "tasks_stopped": tasks_stopped,
            "subscriptions_paused": subs_paused,
            **extra,
        }

    async def _handle_runs(
        self,
        method: str,
        path: str,
        raw_body: bytes,
        actor: AdminActor,
        locale: AdminLocale,
    ) -> tuple[int, dict[str, Any]]:
        manager = self.context.run_manager
        if manager is None:
            raise _APIError(503, "service_unavailable")

        if method == "GET" and path == "/api/v1/runs":
            runs = [
                r.to_dict()
                for r in manager.list_runs()
                if not actor.allowed_scopes
                or r.account_id is None
                or r.account_id in actor.allowed_scopes
                or f"account={r.account_id}" in actor.allowed_scopes
            ]
            return 200, {"items": runs}

        if method == "POST" and path == "/api/v1/runs":
            self._require_role(actor, frozenset({"owner", "operator"}))
            body = self._parse_json(raw_body)
            prompt = str(body.get("prompt", "")).strip()
            if not prompt:
                raise _APIError(400, "invalid_request", details={"field": "prompt"})
            account_id = body.get("account_id")
            if account_id is not None:
                account_id = str(account_id).strip() or None
            self._require_scope(actor, account_id)
            self._check_policy("admin.runs.create", target=account_id)
            conversation_id = body.get("conversation_id")
            if conversation_id is not None:
                conversation_id = str(conversation_id).strip() or None
            req_locale = normalize_admin_locale(
                str(body["locale"]) if body.get("locale") is not None else locale
            )
            record = await manager.start_run(
                prompt,
                actor_id=actor.actor_id,
                locale=req_locale,
                conversation_id=conversation_id,
                account_id=account_id,
            )
            await self._record_audit(
                actor=actor,
                tool_name="admin.run.create",
                summary={"run_id": record.run_id, "account_id": account_id},
            )
            return 202, {
                "ok": True,
                "message": localize("run_started", locale, run_id=record.run_id),
                "run": record.to_dict(),
            }

        if method == "GET" and path.startswith("/api/v1/runs/"):
            if path.endswith("/events"):
                run_id = path.removeprefix("/api/v1/runs/").removesuffix("/events")
                found_run = manager.get_run(run_id)
                if found_run is None:
                    raise _APIError(404, "not_found")
                self._require_scope(actor, found_run.account_id)
                return 200, {
                    "run_id": found_run.run_id,
                    "status": found_run.status,
                    "events": list(found_run.events),
                    "pending_approval_ids": list(found_run.pending_approval_ids),
                }
            run_id = path.removeprefix("/api/v1/runs/")
            found_run = manager.get_run(run_id)
            if found_run is None:
                raise _APIError(404, "not_found")
            self._require_scope(actor, found_run.account_id)
            return 200, {"run": found_run.to_dict()}

        raise _APIError(404, "unsupported_endpoint")

    async def _handle_conversations(
        self,
        method: str,
        path: str,
        actor: AdminActor,
    ) -> tuple[int, dict[str, Any]]:
        if method != "GET":
            raise _APIError(405, "method_not_allowed")
        if self.context.storage is None:
            raise _APIError(503, "service_unavailable")

        if path == "/api/v1/conversations":
            convs = await self.context.storage.conversations.list_conversations(limit=50)
            items = [
                {
                    "id": c.id,
                    "title": _redact_value(c.title, self._known_secrets),
                    "account_id": c.account_id,
                    "updated_at": c.updated_at.isoformat(),
                }
                for c in convs
                if not actor.allowed_scopes
                or c.account_id in actor.allowed_scopes
                or f"account={c.account_id}" in actor.allowed_scopes
            ]
            return 200, {"items": items}

        if path.startswith("/api/v1/conversations/") and path.endswith("/messages"):
            conv_id = path.removeprefix("/api/v1/conversations/").removesuffix("/messages")
            conv = await self.context.storage.conversations.get_conversation(conv_id)
            if conv is None:
                raise _APIError(404, "not_found")
            self._require_scope(actor, conv.account_id)
            msgs = await self.context.storage.conversations.get_messages(conv_id, limit=200)
            items = [
                {
                    "id": m.id,
                    "role": m.role,
                    "content": _redact_value(m.content, self._known_secrets),
                    "created_at": m.created_at.isoformat(),
                }
                for m in msgs
            ]
            return 200, {"conversation_id": conv_id, "items": items}

        raise _APIError(404, "unsupported_endpoint")

    async def _handle_create_session(
        self,
        send: Callable[[dict[str, Any]], Awaitable[None]],
        raw_body: bytes,
        req_headers: dict[str, str],
        locale: AdminLocale,
    ) -> None:
        body = self._parse_json(raw_body)
        token = str(body.get("token", "")).strip()
        if not token:
            raise _APIError(401, "auth_required")
        matched: AdminCredential | None = None
        for cred in self._credentials:
            if hmac.compare_digest(token, cred.token):
                matched = cred
                break
        if matched is None:
            raise _APIError(401, "invalid_credentials")
        sess_id = secrets.token_urlsafe(24)
        csrf_token = secrets.token_urlsafe(24)
        session = AdminSession(
            session_id=sess_id,
            csrf_token=csrf_token,
            actor_id=matched.actor_id,
            role=matched.role,
            locale=matched.locale,
            allowed_scopes=matched.allowed_scopes,
        )
        self._sessions.append(session)
        cookie_parts = [
            f"{self.config.cookie_name}={sess_id}",
            "HttpOnly",
            "SameSite=Strict",
            "Path=/",
        ]
        if self.config.tls_enabled:
            cookie_parts.append("Secure")
        payload = {
            "ok": True,
            "message": localize("auth_session_created", locale),
            "csrf_token": csrf_token,
            "actor": {
                "actor_id": matched.actor_id,
                "role": matched.role,
                "locale": matched.locale,
            },
        }
        await self._send_json(
            send,
            200,
            payload,
            req_headers,
            extra_headers=[(b"set-cookie", "; ".join(cookie_parts).encode("latin-1"))],
        )

    async def _handle_delete_session(
        self,
        send: Callable[[dict[str, Any]], Awaitable[None]],
        session: AdminSession | None,
        req_headers: dict[str, str],
        locale: AdminLocale,
    ) -> None:
        if session is not None and session in self._sessions:
            self._sessions.remove(session)
        clear_cookie = f"{self.config.cookie_name}=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0"
        await self._send_json(
            send,
            200,
            {"ok": True, "message": localize("auth_session_closed", locale)},
            req_headers,
            extra_headers=[(b"set-cookie", clear_cookie.encode("latin-1"))],
        )

    async def _stream_run_events(
        self,
        send: Callable[[dict[str, Any]], Awaitable[None]],
        run_id: str,
        actor: AdminActor,
        req_headers: dict[str, str],
    ) -> None:
        manager = self.context.run_manager
        if manager is None:
            raise _APIError(503, "service_unavailable")
        record = manager.get_run(run_id)
        if record is None:
            raise _APIError(404, "not_found")
        self._require_scope(actor, record.account_id)

        resp_headers: list[tuple[bytes, bytes]] = [
            (b"content-type", b"text/event-stream; charset=utf-8"),
            (b"cache-control", b"no-cache"),
            (b"x-content-type-options", b"nosniff"),
        ]
        origin = req_headers.get("origin")
        if origin and origin in self.config.allowed_origins:
            resp_headers.append((b"access-control-allow-origin", origin.encode("latin-1")))
            resp_headers.append((b"vary", b"Origin"))
        await send({"type": "http.response.start", "status": 200, "headers": resp_headers})

        cursor = 0
        while True:
            while cursor < len(record.events):
                ev = record.events[cursor]
                cursor += 1
                chunk = f"data: {json.dumps(ev, ensure_ascii=False)}\n\n".encode()
                await send({"type": "http.response.body", "body": chunk, "more_body": True})
            if record.status in ("completed", "failed", "cancelled"):
                done_payload = {
                    "kind": "run_state",
                    "status": record.status,
                    "answer": record.answer,
                    "error": record.error,
                    "conversation_id": record.conversation_id,
                }
                chunk = f"data: {json.dumps(done_payload, ensure_ascii=False)}\n\n".encode()
                await send({"type": "http.response.body", "body": chunk, "more_body": False})
                return
            try:
                async with asyncio.timeout(1.0):
                    await record.wait_for_update()
            except TimeoutError:
                await send(
                    {"type": "http.response.body", "body": b": keepalive\n\n", "more_body": True}
                )

    async def _serve_static(
        self,
        send: Callable[[dict[str, Any]], Awaitable[None]],
        method: str,
        path: str,
    ) -> None:
        dist_dir = self.config.web_dist_dir
        if dist_dir is None or not dist_dir.is_dir():
            raise _APIError(404, "not_found")
        resolved_root = dist_dir.resolve()
        rel = path.lstrip("/") or "index.html"
        if "\x00" in rel:
            raise _APIError(400, "invalid_request")
        candidate = (resolved_root / rel).resolve()
        if not candidate.is_relative_to(resolved_root):
            raise _APIError(403, "forbidden")
        if not candidate.is_file():
            if "." in Path(rel).name:
                raise _APIError(404, "not_found")
            candidate = (resolved_root / "index.html").resolve()
            if not candidate.is_file():
                raise _APIError(404, "not_found")

        content_type, _ = mimetypes.guess_type(candidate.name)
        ctype = content_type or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype = f"{ctype}; charset=utf-8"
        raw = candidate.read_bytes()
        headers: list[tuple[bytes, bytes]] = [
            (b"content-type", ctype.encode("ascii")),
            (b"content-length", str(len(raw)).encode("ascii")),
            (b"x-content-type-options", b"nosniff"),
            (b"x-frame-options", b"DENY"),
            (b"referrer-policy", b"no-referrer"),
            (
                b"content-security-policy",
                b"default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'",
            ),
        ]
        await send({"type": "http.response.start", "status": 200, "headers": headers})
        body = b"" if method == "HEAD" else raw
        await send({"type": "http.response.body", "body": body, "more_body": False})

    async def _send_json(
        self,
        send: Callable[[dict[str, Any]], Awaitable[None]],
        status_code: int,
        payload: dict[str, Any],
        req_headers: dict[str, str],
        *,
        extra_headers: list[tuple[bytes, bytes]] | None = None,
    ) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        resp_headers: list[tuple[bytes, bytes]] = [
            (b"content-type", b"application/json; charset=utf-8"),
            (b"content-length", str(len(raw)).encode("ascii")),
            (b"cache-control", b"no-store"),
        ]
        if extra_headers:
            resp_headers.extend(extra_headers)
        origin = req_headers.get("origin")
        if origin and origin in self.config.allowed_origins:
            resp_headers.append((b"access-control-allow-origin", origin.encode("latin-1")))
            resp_headers.append((b"vary", b"Origin"))
        await send({"type": "http.response.start", "status": status_code, "headers": resp_headers})
        await send({"type": "http.response.body", "body": raw, "more_body": False})


def create_admin_asgi_app(
    config: AdminAPIConfig,
    context: AdminAPIContext,
    *,
    credentials: list[AdminCredential] | None = None,
    sessions: list[AdminSession] | None = None,
    idempotency: IdempotencyStore | None = None,
) -> AdminRouter:
    """Create the ASGI 3.0 Admin API application."""
    return AdminRouter(
        config,
        context,
        credentials=credentials,
        sessions=sessions,
        idempotency=idempotency,
    )


class AdminAPIServer:
    """Lightweight loopback asyncio HTTP/1.1 server hosting :class:`AdminRouter`."""

    def __init__(
        self,
        config: AdminAPIConfig,
        context: AdminAPIContext,
        *,
        credentials: list[AdminCredential] | None = None,
        sessions: list[AdminSession] | None = None,
    ) -> None:
        self.config = config
        self.app = create_admin_asgi_app(
            config,
            context,
            credentials=credentials,
            sessions=sessions,
        )
        self._server: asyncio.AbstractServer | None = None
        self._container_server: asyncio.AbstractServer | None = None
        self.bound_port: int = 0

    async def start(self) -> None:
        ssl_ctx: ssl.SSLContext | None = None
        if self.config.tls_enabled:
            if self.config.tls_cert_file is None or self.config.tls_key_file is None:
                raise ValueError("tls_enabled=True requires tls_cert_file and tls_key_file")
            if not self.config.tls_cert_file.is_file() or not self.config.tls_key_file.is_file():
                raise ValueError("Configured TLS certificate or key file does not exist")
            ssl_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ssl_ctx.load_cert_chain(
                certfile=str(self.config.tls_cert_file),
                keyfile=str(self.config.tls_key_file),
            )
        self._server = await asyncio.start_server(
            self._handle_client,
            host=self.config.host,
            port=self.config.port,
            ssl=ssl_ctx,
        )
        sockets = self._server.sockets
        if sockets:
            self.bound_port = int(sockets[0].getsockname()[1])
        if is_loopback_host(self.config.host) and await asyncio.to_thread(
            Path("/.dockerenv").is_file
        ):
            try:
                container_ip = socket.gethostbyname(socket.gethostname())
            except OSError:
                container_ip = ""
            if container_ip and not is_loopback_host(container_ip):
                self._container_server = await asyncio.start_server(
                    self._handle_client,
                    host=container_ip,
                    port=self.bound_port or self.config.port,
                    ssl=ssl_ctx,
                )

    async def stop(self) -> None:
        if self._container_server is not None:
            self._container_server.close()
            await self._container_server.wait_closed()
            self._container_server = None
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    async def _handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            request_line = await reader.readline()
            if not request_line:
                return
            parts = request_line.decode("latin-1").strip().split(" ", 2)
            if len(parts) < 2:
                return
            method, target = parts[0].upper(), parts[1]
            path, _, query = target.partition("?")
            raw_headers: list[tuple[bytes, bytes]] = []
            content_length = 0
            while True:
                line = await reader.readline()
                if not line or line in (b"\r\n", b"\n"):
                    break
                name, sep, value = line.decode("latin-1").partition(":")
                if sep:
                    clean_name = name.strip()
                    clean_val = value.strip()
                    raw_headers.append(
                        (clean_name.lower().encode("latin-1"), clean_val.encode("latin-1"))
                    )
                    if clean_name.lower() == "content-length":
                        content_length = max(0, int(clean_val))
            body = await reader.readexactly(content_length) if content_length > 0 else b""
            sent_body = False
            status_code = 200
            headers_sent = False

            async def receive() -> dict[str, Any]:
                nonlocal sent_body
                if sent_body:
                    return {"type": "http.disconnect"}
                sent_body = True
                return {"type": "http.request", "body": body, "more_body": False}

            async def send(message: dict[str, Any]) -> None:
                nonlocal status_code, headers_sent
                if message["type"] == "http.response.start":
                    status_code = int(message["status"])
                    resp_headers = list(message.get("headers", []))
                    try:
                        phrase = HTTPStatus(status_code).phrase
                    except ValueError:
                        phrase = "OK"
                    header_lines = [f"HTTP/1.1 {status_code} {phrase}\r\n".encode("latin-1")]
                    for k, v in resp_headers:
                        header_lines.append(k + b": " + v + b"\r\n")
                    header_lines.append(b"connection: close\r\n\r\n")
                    writer.write(b"".join(header_lines))
                    await writer.drain()
                    headers_sent = True
                elif message["type"] == "http.response.body":
                    chunk = bytes(message.get("body", b""))
                    if chunk:
                        writer.write(chunk)
                        await writer.drain()

            scope: dict[str, Any] = {
                "type": "http",
                "asgi": {"version": "3.0"},
                "http_version": "1.1",
                "method": method,
                "path": path,
                "query_string": query.encode("latin-1"),
                "headers": raw_headers,
            }
            await self.app(scope, receive, send)
        finally:
            writer.close()
            await writer.wait_closed()


__all__ = [
    "VALID_ADMIN_ROLES",
    "AdminAPIConfig",
    "AdminAPIContext",
    "AdminAPIServer",
    "AdminActor",
    "AdminApprovalStore",
    "AdminCredential",
    "AdminRole",
    "AdminRouter",
    "AdminSession",
    "IdempotencyStore",
    "PendingApproval",
    "create_admin_asgi_app",
    "is_loopback_host",
]
