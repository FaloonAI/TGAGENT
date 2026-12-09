"""Records that cross the persistence boundary.

Plain dataclasses rather than ORM entities: the storage layer is deliberately
thin, and keeping the records free of database machinery is what makes the
repository protocols swappable.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any


def _now() -> datetime:
    return datetime.now(UTC)


def _new_id() -> str:
    return uuid.uuid4().hex


class MessageRole(StrEnum):
    """Who produced a turn in an agent conversation."""

    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"
    SYSTEM = "system"


@dataclass(slots=True)
class Conversation:
    """A thread of interaction between the operator and the agent."""

    id: str = field(default_factory=_new_id)
    title: str = ""
    account_id: str = "default"
    created_at: datetime = field(default_factory=_now)
    updated_at: datetime = field(default_factory=_now)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class StoredMessage:
    """One persisted turn.

    ``content`` holds the provider-neutral message payload (text plus any tool
    calls / results), so a conversation can be replayed against a different
    provider than the one that produced it.
    """

    id: str = field(default_factory=_new_id)
    conversation_id: str = ""
    role: MessageRole = MessageRole.USER
    content: dict[str, Any] = field(default_factory=dict)
    created_at: datetime = field(default_factory=_now)
    token_estimate: int = 0


class MemoryKind(StrEnum):
    """Classification for stored memory items."""

    FACT = "fact"
    EPISODE = "episode"
    PREFERENCE = "preference"


def build_memory_scope_key(
    *,
    profile_id: str = "default",
    account_id: str = "default",
    chat_id: str | None = None,
    participant_id: str | None = None,
) -> str:
    """Build a deterministic canonical namespace key for scoped memory."""
    prof = profile_id.strip().casefold() or "default"
    acc = account_id.strip().casefold() or "default"
    chat = chat_id.strip() if chat_id is not None and chat_id.strip() else "*"
    part = participant_id.strip() if participant_id is not None and participant_id.strip() else "*"
    return f"profile={prof}|account={acc}|chat={chat}|participant={part}"


@dataclass(slots=True, frozen=True)
class MemoryScope:
    """Namespace coordinates isolating memory across profiles, accounts, chats, and actors."""

    profile_id: str = "default"
    account_id: str = "default"
    chat_id: str | None = None
    participant_id: str | None = None

    @property
    def scope_key(self) -> str:
        return build_memory_scope_key(
            profile_id=self.profile_id,
            account_id=self.account_id,
            chat_id=self.chat_id,
            participant_id=self.participant_id,
        )


@dataclass(slots=True)
class MemoryFact:
    """A durable scoped fact, episode, or preference remembered across runs."""

    id: str = field(default_factory=_new_id)
    key: str = ""
    value: str = ""
    category: str = "general"
    #: Where this came from. Facts derived from Telegram content are marked so a
    #: reviewer can tell operator-stated preferences from model-inferred ones.
    source: str = "agent"
    created_at: datetime = field(default_factory=_now)
    updated_at: datetime = field(default_factory=_now)
    scope_key: str = field(default_factory=lambda: build_memory_scope_key())
    profile_id: str = "default"
    account_id: str = "default"
    chat_id: str | None = None
    participant_id: str | None = None
    kind: MemoryKind = MemoryKind.FACT
    provenance_ref: str = ""
    consent_ref: str | None = None
    expires_at: datetime | None = None
    quarantined: bool = False
    embedding_version: str | None = None


@dataclass(slots=True)
class RollingContextEntry:
    """Bounded rolling chat or participant context entry (reference R02)."""

    id: str = field(default_factory=_new_id)
    scope_key: str = ""
    profile_id: str = "default"
    account_id: str = "default"
    chat_id: str = ""
    participant_id: str | None = None
    dedup_key: str = ""
    content: str = ""
    provenance_ref: str = ""
    consent_ref: str | None = None
    created_at: datetime = field(default_factory=_now)
    expires_at: datetime | None = None


@dataclass(slots=True)
class MemoryEmbedding:
    """Versioned embedding vector bound to a scoped :class:`MemoryFact`."""

    fact_id: str = ""
    scope_key: str = ""
    embedding_version: str = "v1"
    content_hash: str = ""
    dimensions: int = 0
    vector: list[float] = field(default_factory=list)
    updated_at: datetime = field(default_factory=_now)


class SummaryStatus(StrEnum):
    ACTIVE = "active"
    INVALIDATED = "invalidated"
    RESET = "reset"


@dataclass(slots=True)
class MemorySummary:
    """Controlled scope summary with source provenance and revocation status (R03)."""

    id: str = field(default_factory=_new_id)
    scope_key: str = ""
    profile_id: str = "default"
    account_id: str = "default"
    chat_id: str | None = None
    participant_id: str | None = None
    summary_text: str = ""
    source_fact_ids: list[str] = field(default_factory=list)
    source_consent_refs: list[str] = field(default_factory=list)
    status: SummaryStatus = SummaryStatus.ACTIVE
    invalidation_reason: str | None = None
    created_at: datetime = field(default_factory=_now)
    updated_at: datetime = field(default_factory=_now)


class ScheduleKind(StrEnum):
    CRON = "cron"
    INTERVAL = "interval"
    ONCE = "once"


class TaskStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    WAITING_APPROVAL = "waiting_approval"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"
    CANCELLED = "cancelled"
    UNKNOWN_EFFECT = "unknown_effect"


@dataclass(slots=True)
class ScheduledTask:
    """A recurring or one-shot agent run.

    The task is *data*, not a pickled callable: an id, a schedule, and a prompt.
    That is what lets it survive restarts and code upgrades intact.
    """

    id: str = field(default_factory=_new_id)
    name: str = ""
    prompt: str = ""
    kind: ScheduleKind = ScheduleKind.CRON
    #: Cron expression, seconds (interval), or ISO-8601 timestamp (once).
    expression: str = ""
    timezone: str = "UTC"
    enabled: bool = True
    next_run_at: datetime | None = None
    last_run_at: datetime | None = None
    last_status: TaskStatus | None = None
    last_error: str | None = None
    run_count: int = 0
    created_at: datetime = field(default_factory=_now)
    #: Durable job lifecycle, lease, idempotency, consent, and cancellation fields (B13 / ADR-N07).
    owner: str = "owner"
    account_id: str = "default"
    scope_key: str = ""
    revision: int = 0
    lease_owner: str | None = None
    lease_until: datetime | None = None
    attempt: int = 0
    max_attempts: int = 3
    idempotency_key: str | None = None
    effect_dispatched: bool = False
    cancelled_at: datetime | None = None
    cancelled_by: str | None = None
    expires_at: datetime | None = None
    consent_ref: str | None = None
    #: Per-task policy overrides, e.g. forcing read-only for a summary job.
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class ChatWatch:
    """A standing instruction to answer one chat on the owner's behalf.

    Like :class:`ScheduledTask`, it is *data*: a chat, an instruction, and the
    limits that bound it. What fires it is not a clock but somebody else's
    message, which is why every field below except the instruction exists to say
    *when to stop* — a watch that outlives the reason it was created is the
    failure mode worth designing against.
    """

    id: str = field(default_factory=_new_id)
    #: Telegram's *marked* chat id, as events report it: negative for groups and
    #: channels, positive for a private chat. Matching depends on this being the
    #: same form the bridge sees.
    chat_id: int = 0
    account_id: str = "default"
    chat_title: str = ""
    #: The operator's standing instruction, in their words.
    instruction: str = ""
    #: User ids whose messages trigger it. Empty means anyone but the owner,
    #: which is the whole chat in a private conversation.
    senders: list[int] = field(default_factory=list)
    enabled: bool = True
    created_at: datetime = field(default_factory=_now)
    #: When it stops on its own. Never ``None`` in practice — the tool applies a
    #: default — but nullable so a deliberate forever-watch is expressible.
    expires_at: datetime | None = None
    max_replies: int = 20
    reply_count: int = 0
    last_reply_at: datetime | None = None
    #: Why it is no longer enabled, for the operator asking "what happened?".
    stopped_because: str | None = None
    #: Conversation the replies continue, plus provenance.
    metadata: dict[str, Any] = field(default_factory=dict)

    def expired(self, now: datetime) -> bool:
        return self.expires_at is not None and now >= self.expires_at

    def exhausted(self) -> bool:
        return self.reply_count >= self.max_replies

    def matches_sender(self, sender_id: int | None) -> bool:
        return not self.senders or (sender_id is not None and sender_id in self.senders)


@dataclass(slots=True)
class AuditEntry:
    """One security-relevant event.

    Written for every Telegram call the gateway sees, allowed or not, plus
    sandbox executions and confirmation outcomes. This is the record an operator
    reads when asking "what did it actually do?".
    """

    id: str = field(default_factory=_new_id)
    run_id: str = ""
    conversation_id: str | None = None
    account_id: str = "default"
    timestamp: datetime = field(default_factory=_now)
    #: Logical operation name, e.g. ``messages.SendMessage`` or ``sandbox.execute``.
    method: str = ""
    risk: str = ""
    decision: str = ""
    #: Peer/chat the operation targeted, when there is one.
    target: str | None = None
    #: Hash of the arguments. The arguments themselves are user data and are not
    #: stored by default; the digest still proves two calls were identical.
    argument_digest: str = ""
    #: Small, redacted argument summary when ``log_call_arguments`` is enabled.
    argument_preview: str | None = None
    succeeded: bool = True
    error: str | None = None
    duration_ms: float = 0.0
    #: Injection-scanner score for the content this call returned, 0.0 when clean.
    #: Separate from ``error`` on purpose: flagged content is not a failed call.
    suspicion: float = 0.0
    #: Where the call came from: ``tool``, ``sandbox``, or ``scheduler``.
    origin: str = "tool"


class SubscriptionEventState(StrEnum):
    """Durable state of an ingested event under a subscription."""

    CLAIMED = "claimed"
    PROCESSED = "processed"
    SKIPPED = "skipped"
    FAILED = "failed"


class NotificationState(StrEnum):
    """Durable owner outbox notification lifecycle (ADR-N10)."""

    PENDING = "pending"
    SENDING = "sending"
    SENT = "sent"
    FAILED = "failed"
    CANCELLED = "cancelled"
    UNKNOWN_EFFECT = "unknown_effect"


@dataclass(slots=True)
class EventSubscription:
    """Explicit allowlisted subscription to scoped chat/channel events (default disabled)."""

    id: str = field(default_factory=_new_id)
    scope_key: str = ""
    account_id: str = "default"
    chat_id: int = 0
    owner: str = "owner"
    event_type: str = "channel_post"
    filter_terms: list[str] = field(default_factory=list)
    filter_enabled: bool = True
    enabled: bool = False
    cursor_message_id: int = 0
    last_event_at: datetime | None = None
    expires_at: datetime | None = None
    quota_limit: int = 50
    quota_used: int = 0
    paused: bool = False
    pause_reason: str | None = None
    digest_mode: bool = False
    draft_allowed: bool = False
    consent_ref: str | None = None
    created_at: datetime = field(default_factory=_now)
    updated_at: datetime = field(default_factory=_now)

    def expired(self, now: datetime) -> bool:
        return self.expires_at is not None and now >= self.expires_at

    def exhausted(self) -> bool:
        return self.quota_limit >= 0 and self.quota_used >= self.quota_limit


@dataclass(slots=True)
class SubscriptionEventRecord:
    """Deduplicated event state under an EventSubscription."""

    id: str = field(default_factory=_new_id)
    subscription_id: str = ""
    scope_key: str = ""
    event_key: str = ""
    message_id: int = 0
    matched_term: str | None = None
    state: SubscriptionEventState = SubscriptionEventState.CLAIMED
    summary_text: str | None = None
    draft_text: str | None = None
    created_at: datetime = field(default_factory=_now)
    updated_at: datetime = field(default_factory=_now)


@dataclass(slots=True)
class OwnerNotification:
    """Durable owner-only notification queued in the outbox."""

    id: str = field(default_factory=_new_id)
    subscription_id: str | None = None
    scope_key: str = ""
    recipient_id: int = 0
    dedup_key: str = ""
    event_type: str = "channel_post"
    title_ru: str = ""
    body_ru: str = ""
    state: NotificationState = NotificationState.PENDING
    attempts: int = 0
    max_attempts: int = 3
    effect_dispatched: bool = False
    expires_at: datetime | None = None
    next_attempt_at: datetime | None = None
    last_error: str | None = None
    created_at: datetime = field(default_factory=_now)
    updated_at: datetime = field(default_factory=_now)
    sent_at: datetime | None = None
