"""Durable owner-only notification outbox (ADR-N10, R08, R12)."""

from __future__ import annotations

import inspect
import re
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime, timedelta

from tgagent.observability.logging import get_logger
from tgagent.storage.base import NotificationRepository, SubscriptionRepository
from tgagent.storage.models import (
    EventSubscription,
    NotificationState,
    OwnerNotification,
)

log = get_logger(__name__)

Clock = Callable[[], datetime]
NotificationSender = Callable[[OwnerNotification], Awaitable[None] | None]

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bsk-[A-Za-z0-9_-]{10,}\b"), "[REDACTED_KEY]"),
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._-]{6,}\b"), "Bearer [REDACTED]"),
    (re.compile(r"\bbot\d{6,}:[A-Za-z0-9_-]{10,}\b"), "bot[REDACTED]"),
)


def redact_notification_text(text: str, *, max_length: int = 360) -> str:
    """Scrub secret-like tokens, normalize whitespace, and bound length."""
    cleaned = " ".join(text.split())
    for pattern, replacement in _SECRET_PATTERNS:
        cleaned = pattern.sub(replacement, cleaned)
    if len(cleaned) > max_length:
        return f"{cleaned[: max_length - 1].rstrip()}…"
    return cleaned


def build_digest_ru(notifications: Sequence[OwnerNotification]) -> str:
    """Format a compact Russian digest for owner review."""
    if not notifications:
        return "Дайджест уведомлений: новых событий нет."
    lines = [f"Дайджест уведомлений ({len(notifications)}):"]
    for idx, item in enumerate(notifications, start=1):
        lines.append(
            f"{idx}. {item.title_ru}: {redact_notification_text(item.body_ru, max_length=160)}"
        )
    return "\n".join(lines)


class NotificationOutbox:
    """Durable owner notification queue with bounded retries and unknown_effect."""

    def __init__(
        self,
        notifications: NotificationRepository,
        subscriptions: SubscriptionRepository,
        *,
        sender: NotificationSender | None = None,
        retry_delay_seconds: int = 0,
        clock: Clock | None = None,
    ) -> None:
        self._notifications = notifications
        self._subscriptions = subscriptions
        self._sender = sender
        self._retry_delay_seconds = max(0, retry_delay_seconds)
        self._clock: Clock = clock or (lambda: datetime.now(UTC))

    async def enqueue_for_event(
        self,
        subscription: EventSubscription,
        *,
        recipient_id: int,
        event_key: str,
        matched_term: str | None,
        summary_text: str,
        draft_text: str | None = None,
        expires_at: datetime | None = None,
    ) -> OwnerNotification:
        """Create and enqueue a redacted Russian owner notification."""
        now = self._clock()
        title_ru = f"Событие подписки ({subscription.event_type})"
        safe_summary = redact_notification_text(summary_text)
        parts = [f"Чат {subscription.chat_id}"]
        if matched_term:
            parts.append(f"совпадение: «{redact_notification_text(matched_term, max_length=48)}»")
        body_lines = [f"{', '.join(parts)}.", safe_summary]
        if draft_text and subscription.draft_allowed:
            body_lines.append(
                f"Черновик (требует подтверждения): {redact_notification_text(draft_text, max_length=200)}"
            )
        notification = OwnerNotification(
            subscription_id=subscription.id,
            scope_key=subscription.scope_key,
            recipient_id=recipient_id,
            dedup_key=f"{subscription.id}:{event_key}",
            event_type=subscription.event_type,
            title_ru=title_ru,
            body_ru="\n".join(body_lines),
            state=NotificationState.PENDING,
            expires_at=expires_at,
            created_at=now,
            updated_at=now,
        )
        return await self._notifications.enqueue(notification)

    async def dispatch_pending(self, *, limit: int = 50) -> dict[str, int]:
        """Dispatch due pending notifications, rechecking pause/revocation before send."""
        now = self._clock()
        due = await self._notifications.list_due(now=now, limit=limit)
        stats = {
            "sent": 0,
            "retried": 0,
            "failed": 0,
            "cancelled": 0,
            "unknown_effect": 0,
        }
        for item in due:
            if item.expires_at is not None and now >= item.expires_at:
                item.state = NotificationState.FAILED
                item.last_error = "expired"
                item.updated_at = now
                await self._notifications.update(item)
                stats["failed"] += 1
                continue

            if item.subscription_id is not None:
                sub = await self._subscriptions.get(item.subscription_id)
                if sub is None or not sub.enabled or sub.paused or sub.expired(now):
                    item.state = NotificationState.CANCELLED
                    item.last_error = "subscription_inactive_or_paused"
                    item.updated_at = now
                    await self._notifications.update(item)
                    stats["cancelled"] += 1
                    continue

            if self._sender is None:
                continue

            item.state = NotificationState.SENDING
            item.attempts += 1
            item.effect_dispatched = True
            item.updated_at = now
            await self._notifications.update(item)

            try:
                maybe_awaitable = self._sender(item)
                if inspect.isawaitable(maybe_awaitable):
                    await maybe_awaitable
            except TimeoutError as exc:
                item.state = NotificationState.UNKNOWN_EFFECT
                item.last_error = f"timeout: {exc}"
                item.updated_at = self._clock()
                await self._notifications.update(item)
                stats["unknown_effect"] += 1
                log.warning(
                    "notification.unknown_effect",
                    notification_id=item.id,
                    subscription_id=item.subscription_id,
                    error=str(exc),
                )
            except (OSError, RuntimeError, ValueError) as exc:
                finished_at = self._clock()
                item.last_error = str(exc)
                item.updated_at = finished_at
                if item.attempts >= item.max_attempts:
                    item.state = NotificationState.FAILED
                    stats["failed"] += 1
                else:
                    # Failed before confirmed external effect dispatch -> bounded retry.
                    item.state = NotificationState.PENDING
                    item.effect_dispatched = False
                    item.next_attempt_at = finished_at + timedelta(
                        seconds=self._retry_delay_seconds
                    )
                    stats["retried"] += 1
                await self._notifications.update(item)
            else:
                sent_at = self._clock()
                item.state = NotificationState.SENT
                item.sent_at = sent_at
                item.updated_at = sent_at
                item.last_error = None
                await self._notifications.update(item)
                stats["sent"] += 1

        return stats

    async def reconcile_unknown(
        self,
        notification_id: str,
        *,
        resolved_sent: bool,
        note: str | None = None,
    ) -> OwnerNotification:
        """Owner reconciliation of an UNKNOWN_EFFECT notification."""
        item = await self._notifications.get(notification_id)
        if item is None:
            raise KeyError(f"Notification not found: {notification_id}")
        if item.state != NotificationState.UNKNOWN_EFFECT:
            raise ValueError(f"Notification {notification_id} is not in unknown_effect state")
        now = self._clock()
        if resolved_sent:
            item.state = NotificationState.SENT
            item.sent_at = now
            item.last_error = note
        else:
            item.state = NotificationState.CANCELLED
            item.last_error = note or "reconciled_not_sent"
        item.updated_at = now
        return await self._notifications.update(item)

    async def cancel_for_subscription(self, subscription_id: str, *, reason: str) -> int:
        """Cancel all queued pending notifications for a paused/revoked subscription."""
        return await self._notifications.cancel_for_subscription(
            subscription_id,
            reason=reason,
            now=self._clock(),
        )
