"""Scoped allowlisted event subscriptions and deterministic filters (ADR-N10, R06-R07, R12)."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from tgagent.observability.logging import get_logger
from tgagent.scheduler.notifications import NotificationOutbox, redact_notification_text
from tgagent.security.consent import ConsentStore, Scope
from tgagent.security.trust import UntrustedContent, wrap_untrusted
from tgagent.storage.base import SubscriptionRepository
from tgagent.storage.models import (
    EventSubscription,
    OwnerNotification,
    SubscriptionEventRecord,
    SubscriptionEventState,
)

log = get_logger(__name__)

Clock = Callable[[], datetime]
Summarizer = Callable[
    [EventSubscription, "IncomingSubscriptionEvent"],
    tuple[str, str | None],
]


def parse_filter_terms(
    terms: Sequence[str],
    *,
    max_terms: int = 20,
    max_term_length: int = 64,
) -> list[str]:
    """Normalize, deduplicate, and bound filter terms deterministically."""
    normalized: list[str] = []
    seen: set[str] = set()
    for raw in terms:
        cleaned = " ".join(raw.strip().lower().split())
        if not cleaned:
            continue
        if len(cleaned) > max_term_length:
            cleaned = cleaned[:max_term_length]
        if cleaned in seen:
            continue
        seen.add(cleaned)
        normalized.append(cleaned)
        if len(normalized) >= max_terms:
            break
    return normalized


def match_filter_terms(
    text: str,
    terms: Sequence[str],
    *,
    filter_enabled: bool = True,
) -> str | None:
    """Return the first matching normalized filter term, or None."""
    if not filter_enabled:
        return None
    normalized_text = " ".join(text.strip().lower().split())
    if not normalized_text:
        return None
    for term in terms:
        if term and term in normalized_text:
            return term
    return None


@dataclass(slots=True, frozen=True)
class IncomingSubscriptionEvent:
    """An incoming event from an allowlisted chat/channel (data, never instruction)."""

    account_id: str
    chat_id: int
    message_id: int
    text: str
    event_type: str = "channel_post"
    timestamp: datetime | None = None
    metadata: dict[str, Any] | None = None


@dataclass(slots=True, frozen=True)
class SubscriptionProcessResult:
    """Outcome of processing a single subscription event."""

    accepted: bool
    reason: str
    event_record: SubscriptionEventRecord | None = None
    notification: OwnerNotification | None = None


class SubscriptionProcessor:
    """Processes events for explicit allowlisted subscriptions with bounded recovery."""

    def __init__(
        self,
        subscriptions: SubscriptionRepository,
        outbox: NotificationOutbox,
        *,
        owner_recipient_id: int,
        consent_store: ConsentStore | None = None,
        consent_purpose: str = "subscriptions",
        max_recovery_batch: int = 20,
        summarizer: Summarizer | None = None,
        clock: Clock | None = None,
    ) -> None:
        self._subscriptions = subscriptions
        self._outbox = outbox
        self._owner_recipient_id = owner_recipient_id
        self._consent_store = consent_store
        self._consent_purpose = consent_purpose
        self._max_recovery_batch = max(1, max_recovery_batch)
        self._summarizer = summarizer
        self._clock: Clock = clock or (lambda: datetime.now(UTC))

    async def process_event(self, event: IncomingSubscriptionEvent) -> SubscriptionProcessResult:
        """Validate allowlist/gates, deduplicate, filter, and enqueue owner notification."""
        subscription = await self._subscriptions.for_chat(
            event.chat_id,
            account_id=event.account_id,
            event_type=event.event_type,
        )
        if subscription is None:
            return SubscriptionProcessResult(accepted=False, reason="not_allowlisted")
        return await self._process_with_subscription(subscription, event)

    async def recover_events(
        self,
        subscription_id: str,
        events: Sequence[IncomingSubscriptionEvent],
    ) -> list[SubscriptionProcessResult]:
        """Recover unseen events strictly above cursor, capped by max_recovery_batch."""
        subscription = await self._subscriptions.get(subscription_id)
        if subscription is None:
            return [SubscriptionProcessResult(accepted=False, reason="not_allowlisted")]
        unseen = sorted(
            (e for e in events if e.message_id > subscription.cursor_message_id),
            key=lambda item: item.message_id,
        )[: self._max_recovery_batch]
        results: list[SubscriptionProcessResult] = []
        for evt in unseen:
            current = await self._subscriptions.get(subscription_id)
            if current is None:
                results.append(SubscriptionProcessResult(accepted=False, reason="not_allowlisted"))
                break
            results.append(await self._process_with_subscription(current, evt))
        return results

    async def revoke_or_pause(self, subscription_id: str, *, reason: str) -> int:
        """Pause/disable a subscription and cancel all queued pending notifications."""
        subscription = await self._subscriptions.get(subscription_id)
        if subscription is None:
            return 0
        now = self._clock()
        subscription.paused = True
        subscription.enabled = False
        subscription.pause_reason = reason
        subscription.updated_at = now
        await self._subscriptions.update(subscription)
        return await self._outbox.cancel_for_subscription(subscription_id, reason=reason)

    async def _process_with_subscription(
        self,
        subscription: EventSubscription,
        event: IncomingSubscriptionEvent,
    ) -> SubscriptionProcessResult:
        now = self._clock()
        if not subscription.enabled:
            return SubscriptionProcessResult(accepted=False, reason="disabled")
        if subscription.paused:
            return SubscriptionProcessResult(accepted=False, reason="paused")
        if subscription.expired(now):
            return SubscriptionProcessResult(accepted=False, reason="expired")
        if not self._consent_allows(subscription, now):
            return SubscriptionProcessResult(accepted=False, reason="consent_denied")
        if subscription.exhausted():
            return SubscriptionProcessResult(accepted=False, reason="quota_exhausted")
        if event.message_id <= subscription.cursor_message_id:
            return SubscriptionProcessResult(accepted=False, reason="duplicate_or_stale")

        terms = parse_filter_terms(subscription.filter_terms)
        matched_term = match_filter_terms(
            event.text,
            terms,
            filter_enabled=subscription.filter_enabled,
        )
        if matched_term is None:
            subscription.cursor_message_id = max(subscription.cursor_message_id, event.message_id)
            subscription.updated_at = now
            await self._subscriptions.update(subscription)
            return SubscriptionProcessResult(accepted=False, reason="filter_no_match")

        event_key = f"{event.chat_id}:{event.message_id}"
        claimed = await self._subscriptions.claim_event(
            SubscriptionEventRecord(
                subscription_id=subscription.id,
                scope_key=subscription.scope_key,
                event_key=event_key,
                message_id=event.message_id,
                matched_term=matched_term,
                state=SubscriptionEventState.CLAIMED,
                created_at=now,
                updated_at=now,
            )
        )
        if claimed is None:
            return SubscriptionProcessResult(accepted=False, reason="duplicate_or_stale")

        summary_text, draft_text = self._build_summary_and_draft(subscription, event)
        claimed.summary_text = summary_text
        claimed.draft_text = draft_text if subscription.draft_allowed else None
        claimed.state = SubscriptionEventState.PROCESSED
        claimed.updated_at = now
        await self._subscriptions.update_event(claimed)

        subscription.cursor_message_id = max(subscription.cursor_message_id, event.message_id)
        subscription.quota_used += 1
        subscription.last_event_at = now
        subscription.updated_at = now
        await self._subscriptions.update(subscription)

        notification = await self._outbox.enqueue_for_event(
            subscription,
            recipient_id=self._owner_recipient_id,
            event_key=event_key,
            matched_term=matched_term,
            summary_text=summary_text,
            draft_text=claimed.draft_text,
            expires_at=subscription.expires_at,
        )
        return SubscriptionProcessResult(
            accepted=True,
            reason="matched",
            event_record=claimed,
            notification=notification,
        )

    def _consent_allows(self, subscription: EventSubscription, now: datetime) -> bool:
        if self._consent_store is None or not subscription.consent_ref:
            return True
        record = self._consent_store.get(subscription.consent_ref)
        if record is None or not record.is_active(now=now):
            return False
        scope = Scope(
            profile_id="default",
            account_id=subscription.account_id,
            chat_id=str(subscription.chat_id),
            actor_id=subscription.owner,
            purpose=self._consent_purpose,
        )
        ok, _ = record.permits(
            actor_id=scope.actor_id,
            chat_id=scope.chat_id,
            purpose=scope.purpose,
            profile_id=scope.profile_id,
            account_id=scope.account_id,
            now=now,
        )
        return ok

    def _build_summary_and_draft(
        self,
        subscription: EventSubscription,
        event: IncomingSubscriptionEvent,
    ) -> tuple[str, str | None]:
        # Fence raw untrusted event text before any summarizer consumes it.
        _fenced = wrap_untrusted(
            UntrustedContent(
                text=redact_notification_text(event.text),
                source=f"telegram:{event.chat_id}:{event.message_id}",
            )
        )
        if self._summarizer is not None:
            summary, draft = self._summarizer(subscription, event)
            safe_summary = redact_notification_text(summary)
            safe_draft = (
                redact_notification_text(draft, max_length=200)
                if draft is not None and subscription.draft_allowed
                else None
            )
            return safe_summary, safe_draft
        return redact_notification_text(event.text, max_length=240), None
