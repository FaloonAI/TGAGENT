"""Repository protocols.

The rest of the project depends on these interfaces, never on SQLite. They are
narrow on purpose: every method here is one an existing caller needs, so a
Postgres or in-memory implementation is a bounded amount of work.
"""

from __future__ import annotations

from datetime import datetime
from typing import Protocol, runtime_checkable

from tgagent.persona.models import PersonaAssignment, PersonaExample, PersonaProfile
from tgagent.security.consent import ConsentStore
from tgagent.storage.models import (
    AuditEntry,
    ChatWatch,
    Conversation,
    EventSubscription,
    MemoryEmbedding,
    MemoryFact,
    MemoryScope,
    MemorySummary,
    NotificationState,
    OwnerNotification,
    RollingContextEntry,
    ScheduledTask,
    StoredMessage,
    SubscriptionEventRecord,
)


@runtime_checkable
class ConversationRepository(Protocol):
    """Agent conversations and their turns."""

    async def create_conversation(self, conversation: Conversation) -> Conversation: ...

    async def get_conversation(self, conversation_id: str) -> Conversation | None: ...

    async def list_conversations(
        self, *, limit: int = 20, offset: int = 0, account_id: str | None = None
    ) -> list[Conversation]: ...

    async def touch_conversation(
        self, conversation_id: str, *, title: str | None = None
    ) -> None: ...

    async def delete_conversation(self, conversation_id: str) -> bool: ...

    async def add_message(self, message: StoredMessage) -> StoredMessage: ...

    async def get_messages(
        self, conversation_id: str, *, limit: int | None = None
    ) -> list[StoredMessage]:
        """Return turns oldest-first. ``limit`` keeps the *most recent* N."""
        ...


@runtime_checkable
class MemoryRepository(Protocol):
    """Long-lived scoped facts, preferences, and rolling context."""

    async def put(self, fact: MemoryFact) -> MemoryFact:
        """Insert, or update the existing fact with the same ``(scope_key, key)``."""
        ...

    async def get(
        self,
        key: str,
        *,
        scope: MemoryScope | None = None,
        now: datetime | None = None,
        consent_store: ConsentStore | None = None,
    ) -> MemoryFact | None: ...

    async def search(
        self,
        query: str,
        *,
        scope: MemoryScope | None = None,
        limit: int = 20,
        now: datetime | None = None,
        consent_store: ConsentStore | None = None,
    ) -> list[MemoryFact]: ...

    async def list_all(
        self,
        *,
        category: str | None = None,
        scope: MemoryScope | None = None,
        limit: int = 200,
        now: datetime | None = None,
        consent_store: ConsentStore | None = None,
    ) -> list[MemoryFact]: ...

    async def delete(self, key: str, *, scope: MemoryScope | None = None) -> bool: ...

    async def list_quarantined(self, *, limit: int = 200) -> list[MemoryFact]: ...

    async def assign_scope(
        self, fact_id: str, scope: MemoryScope, *, consent_ref: str | None = None
    ) -> MemoryFact | None: ...

    async def delete_by_scope(self, scope: MemoryScope) -> int: ...

    async def prune_expired(self, *, now: datetime | None = None) -> int: ...

    async def append_context(
        self, entry: RollingContextEntry, *, max_entries: int = 20
    ) -> RollingContextEntry: ...

    async def read_conversation_context(
        self,
        *,
        scope: MemoryScope,
        max_chat_entries: int = 20,
        max_participant_entries: int = 10,
        now: datetime | None = None,
        consent_store: ConsentStore | None = None,
    ) -> dict[str, list[RollingContextEntry]]: ...

    async def upsert_embedding(self, embedding: MemoryEmbedding) -> MemoryEmbedding: ...

    async def get_embeddings_for_scope(
        self, scope: MemoryScope, *, embedding_version: str | None = None
    ) -> dict[str, MemoryEmbedding]: ...

    async def delete_embedding(self, fact_id: str) -> bool: ...

    async def put_summary(self, summary: MemorySummary) -> MemorySummary: ...

    async def get_summary(
        self, scope: MemoryScope, *, include_invalidated: bool = False
    ) -> MemorySummary | None: ...

    async def invalidate_summaries(
        self,
        *,
        scope: MemoryScope | None = None,
        consent_ref: str | None = None,
        fact_id: str | None = None,
        reason: str = "source_revoked",
    ) -> int: ...

    async def reset_summary(self, scope: MemoryScope, *, reason: str = "owner_reset") -> bool: ...


@runtime_checkable
class TaskRepository(Protocol):
    """Scheduled agent runs."""

    async def create(self, task: ScheduledTask) -> ScheduledTask: ...

    async def get(self, task_id: str) -> ScheduledTask | None: ...

    async def get_by_name(
        self, name: str, *, account_id: str | None = None
    ) -> ScheduledTask | None: ...

    async def list_all(
        self, *, enabled_only: bool = False, account_id: str | None = None
    ) -> list[ScheduledTask]: ...

    async def due(
        self, now: datetime, *, limit: int = 10, account_id: str | None = None
    ) -> list[ScheduledTask]:
        """Enabled tasks whose ``next_run_at`` has passed."""
        ...

    async def update(self, task: ScheduledTask) -> ScheduledTask: ...

    async def delete(self, task_id: str) -> bool: ...

    async def claim(
        self,
        task_id: str,
        now: datetime,
        *,
        lease_owner: str = "default",
        lease_seconds: float = 60.0,
        idempotency_key: str | None = None,
    ) -> bool:
        """Atomically mark a task as running with a bounded lease. False if already claimed."""
        ...

    async def renew_lease(
        self,
        task_id: str,
        *,
        lease_owner: str,
        lease_until: datetime,
        revision: int,
    ) -> bool:
        """Extend the lease for an active run matching ``lease_owner`` and ``revision``."""
        ...

    async def mark_effect_dispatched(
        self,
        task_id: str,
        *,
        idempotency_key: str | None = None,
        revision: int | None = None,
    ) -> bool:
        """Record that an external side effect has been dispatched for the active run."""
        ...

    async def cancel(
        self,
        task_id: str,
        *,
        cancelled_by: str,
        now: datetime,
        reason: str | None = None,
    ) -> bool:
        """Owner cancellation: disable the task and transition it to CANCELLED."""
        ...

    async def recover_stale_leases(
        self, now: datetime, *, account_id: str | None = None
    ) -> list[ScheduledTask]:
        """Reconcile expired leases: pre-effect -> PENDING/FAILED, post-effect -> UNKNOWN_EFFECT."""
        ...


@runtime_checkable
class WatchRepository(Protocol):
    """Standing instructions to answer a chat automatically."""

    async def create(self, watch: ChatWatch) -> ChatWatch:
        """Insert, replacing any existing watch on the same chat."""
        ...

    async def get(self, watch_id: str) -> ChatWatch | None: ...

    async def for_chat(self, chat_id: int, *, account_id: str | None = None) -> ChatWatch | None:
        """The enabled watch on *chat_id*, if there is one.

        On the hot path: the bridge asks this for every message that is not a
        command, so it is a single indexed lookup by design.
        """
        ...

    async def list_all(
        self, *, enabled_only: bool = False, account_id: str | None = None
    ) -> list[ChatWatch]: ...

    async def update(self, watch: ChatWatch) -> ChatWatch: ...

    async def delete(self, watch_id: str) -> bool: ...

    async def disable_all(self, *, reason: str, account_id: str | None = None) -> int:
        """Stop every watch at once. Returns how many were stopped."""
        ...


@runtime_checkable
class AuditRepository(Protocol):
    """The security audit trail."""

    async def record(self, entry: AuditEntry) -> None: ...

    async def list_recent(
        self,
        *,
        run_id: str | None = None,
        account_id: str | None = None,
        limit: int = 100,
    ) -> list[AuditEntry]: ...

    async def prune(self, older_than: datetime) -> int: ...


@runtime_checkable
class PersonaRepository(Protocol):
    """Persistence contract for versioned personas, assignments, and scoped examples."""

    async def save_profile(self, profile: PersonaProfile) -> PersonaProfile: ...

    async def get_profile(self, persona_id: str, *, version: int) -> PersonaProfile | None: ...

    async def get_latest_profile(
        self, persona_id: str, *, active_only: bool = False
    ) -> PersonaProfile | None: ...

    async def list_profiles(self) -> list[PersonaProfile]: ...

    async def assign(self, assignment: PersonaAssignment) -> PersonaAssignment: ...

    async def get_assignment(self, scope_key: str) -> PersonaAssignment | None: ...

    async def remove_assignment(self, scope_key: str) -> bool: ...

    async def add_example(self, example: PersonaExample) -> PersonaExample: ...

    async def list_examples(
        self, persona_id: str, *, scope_key: str, limit: int = 20
    ) -> list[PersonaExample]: ...

    async def remove_example(self, example_id: str) -> bool: ...


@runtime_checkable
class SubscriptionRepository(Protocol):
    """Persistence contract for scoped event subscriptions and event checkpoints."""

    async def create(self, subscription: EventSubscription) -> EventSubscription: ...

    async def get(self, subscription_id: str) -> EventSubscription | None: ...

    async def for_chat(
        self,
        chat_id: int,
        *,
        account_id: str = "default",
        event_type: str = "channel_post",
    ) -> EventSubscription | None: ...

    async def list_all(
        self, *, enabled_only: bool = False, account_id: str | None = None
    ) -> list[EventSubscription]: ...

    async def update(self, subscription: EventSubscription) -> EventSubscription: ...

    async def claim_event(
        self, event: SubscriptionEventRecord
    ) -> SubscriptionEventRecord | None: ...

    async def update_event(self, event: SubscriptionEventRecord) -> SubscriptionEventRecord: ...

    async def list_events(
        self, subscription_id: str, *, limit: int = 100
    ) -> list[SubscriptionEventRecord]: ...


@runtime_checkable
class NotificationRepository(Protocol):
    """Persistence contract for durable owner notifications (outbox)."""

    async def enqueue(self, notification: OwnerNotification) -> OwnerNotification: ...

    async def get(self, notification_id: str) -> OwnerNotification | None: ...

    async def list_due(self, *, now: datetime, limit: int = 50) -> list[OwnerNotification]: ...

    async def list_by_state(
        self, state: NotificationState, *, limit: int = 100
    ) -> list[OwnerNotification]: ...

    async def update(self, notification: OwnerNotification) -> OwnerNotification: ...

    async def cancel_for_subscription(
        self, subscription_id: str, *, reason: str, now: datetime
    ) -> int: ...


@runtime_checkable
class Storage(Protocol):
    """The composed persistence surface handed to the composition root."""

    @property
    def conversations(self) -> ConversationRepository: ...

    @property
    def memory(self) -> MemoryRepository: ...

    @property
    def tasks(self) -> TaskRepository: ...

    @property
    def watches(self) -> WatchRepository: ...

    @property
    def audit(self) -> AuditRepository: ...

    @property
    def personas(self) -> PersonaRepository: ...

    @property
    def subscriptions(self) -> SubscriptionRepository: ...

    @property
    def notifications(self) -> NotificationRepository: ...

    async def connect(self) -> None: ...

    async def close(self) -> None: ...
