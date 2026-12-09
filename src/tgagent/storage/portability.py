"""Cross-backend storage export, import, encrypted snapshots, and rollback (ADR-0008)."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from typing import Any, Final

from pydantic import BaseModel, Field

from tgagent.errors import CryptoError, StorageError
from tgagent.persona.models import (
    ExampleSource,
    PersonaAssignment,
    PersonaExample,
    PersonaProfile,
    PersonaStatus,
)
from tgagent.security.crypto import (
    ENVELOPE_MAGIC,
    KeyDomain,
    decrypt_bytes,
    encrypt_bytes,
    write_private_file,
)
from tgagent.storage.base import Storage
from tgagent.storage.models import (
    AuditEntry,
    ChatWatch,
    Conversation,
    EventSubscription,
    MemoryEmbedding,
    MemoryFact,
    MemoryKind,
    MemorySummary,
    MessageRole,
    NotificationState,
    OwnerNotification,
    RollingContextEntry,
    ScheduledTask,
    ScheduleKind,
    StoredMessage,
    SubscriptionEventRecord,
    SubscriptionEventState,
    SummaryStatus,
    TaskStatus,
)

SNAPSHOT_FORMAT_VERSION: Final = 1
MAX_SUPPORTED_SCHEMA_VERSION: Final = 9


def _serialize_value(val: Any) -> Any:
    if isinstance(val, datetime):
        dt = val if val.tzinfo is not None else val.replace(tzinfo=UTC)
        return dt.astimezone(UTC).isoformat()
    if isinstance(val, Enum):
        return val.value
    if isinstance(val, dict):
        return {str(k): _serialize_value(v) for k, v in val.items()}
    if isinstance(val, list | tuple):
        return [_serialize_value(v) for v in val]
    return val


def _dc_to_dict(obj: Any) -> dict[str, Any]:
    return {k: _serialize_value(v) for k, v in asdict(obj).items()}


def _parse_dt(val: Any) -> datetime | None:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val if val.tzinfo else val.replace(tzinfo=UTC)
    parsed = datetime.fromisoformat(str(val))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _require_dt(val: Any) -> datetime:
    parsed = _parse_dt(val)
    if parsed is None:
        raise StorageError("Snapshot timestamp cannot be null.")
    return parsed


class StorageSnapshot(BaseModel):
    """Canonical versioned export covering all persistence repositories."""

    format_version: int = SNAPSHOT_FORMAT_VERSION
    schema_version: int = MAX_SUPPORTED_SCHEMA_VERSION
    source_backend: str = "sqlite"
    exported_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    checksum_sha256: str = ""

    conversations: list[dict[str, Any]] = Field(default_factory=list)
    messages: list[dict[str, Any]] = Field(default_factory=list)
    memory_facts: list[dict[str, Any]] = Field(default_factory=list)
    rolling_context: list[dict[str, Any]] = Field(default_factory=list)
    memory_embeddings: list[dict[str, Any]] = Field(default_factory=list)
    memory_summaries: list[dict[str, Any]] = Field(default_factory=list)
    personas: list[dict[str, Any]] = Field(default_factory=list)
    persona_assignments: list[dict[str, Any]] = Field(default_factory=list)
    persona_examples: list[dict[str, Any]] = Field(default_factory=list)
    tasks: list[dict[str, Any]] = Field(default_factory=list)
    watches: list[dict[str, Any]] = Field(default_factory=list)
    audit_entries: list[dict[str, Any]] = Field(default_factory=list)
    subscriptions: list[dict[str, Any]] = Field(default_factory=list)
    subscription_events: list[dict[str, Any]] = Field(default_factory=list)
    owner_notifications: list[dict[str, Any]] = Field(default_factory=list)

    def compute_checksum(self) -> str:
        payload = self.model_dump(mode="json", exclude={"checksum_sha256"})
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class MigrationImportResult:
    """Outcome summary of an import or rollback operation."""

    rollback_path: Path | None = None
    imported_counts: dict[str, int] = field(default_factory=dict)


async def export_storage_snapshot(
    storage: Storage,
    *,
    source_backend: str = "sqlite",
    account_id: str | None = None,
) -> StorageSnapshot:
    """Export all persistence entities from *storage* into a verified snapshot."""
    conversations = await storage.conversations.list_conversations(
        limit=100_000, offset=0, account_id=account_id
    )
    messages: list[dict[str, Any]] = []
    for conv in conversations:
        msgs = await storage.conversations.get_messages(conv.id, limit=None)
        messages.extend(_dc_to_dict(m) for m in msgs)

    facts: list[dict[str, Any]] = []
    rolling_ctx: list[dict[str, Any]] = []
    embeddings: list[dict[str, Any]] = []
    summaries: list[dict[str, Any]] = []
    assignments: list[dict[str, Any]] = []
    examples: list[dict[str, Any]] = []

    if hasattr(storage, "query"):
        query_fn = storage.query
        fact_rows = await query_fn("SELECT * FROM memory_facts")
        facts = [dict(r) for r in fact_rows]
        ctx_rows = await query_fn("SELECT * FROM memory_context_entries")
        rolling_ctx = [dict(r) for r in ctx_rows]
        emb_rows = await query_fn("SELECT * FROM memory_embeddings")
        embeddings = [dict(r) for r in emb_rows]
        sum_rows = await query_fn("SELECT * FROM memory_summaries")
        summaries = [dict(r) for r in sum_rows]
        asgn_rows = await query_fn("SELECT * FROM persona_assignments")
        assignments = [dict(r) for r in asgn_rows]
        ex_rows = await query_fn("SELECT * FROM persona_examples")
        examples = [dict(r) for r in ex_rows]
        if account_id is not None:
            facts = [r for r in facts if str(r.get("account_id", "default")) == account_id]
            rolling_ctx = [
                r for r in rolling_ctx if str(r.get("account_id", "default")) == account_id
            ]
            summaries = [r for r in summaries if str(r.get("account_id", "default")) == account_id]
            fact_ids = {str(r["id"]) for r in facts}
            embeddings = [r for r in embeddings if str(r.get("fact_id")) in fact_ids]
            assignments = [
                r for r in assignments if f"account={account_id}" in str(r.get("scope_key", ""))
            ]
            examples = [
                r for r in examples if f"account={account_id}" in str(r.get("scope_key", ""))
            ]

    personas = [_dc_to_dict(p) for p in await storage.personas.list_profiles()]
    tasks = [_dc_to_dict(t) for t in await storage.tasks.list_all(account_id=account_id)]
    watches = [_dc_to_dict(w) for w in await storage.watches.list_all(account_id=account_id)]
    audit_entries = [
        _dc_to_dict(a)
        for a in await storage.audit.list_recent(account_id=account_id, limit=100_000)
    ]
    subscriptions = await storage.subscriptions.list_all(account_id=account_id)
    sub_events: list[dict[str, Any]] = []
    for sub in subscriptions:
        evts = await storage.subscriptions.list_events(sub.id, limit=100_000)
        sub_events.extend(_dc_to_dict(e) for e in evts)

    notifications: list[OwnerNotification] = []
    for st in NotificationState:
        notifications.extend(await storage.notifications.list_by_state(st, limit=100_000))

    snapshot = StorageSnapshot(
        source_backend=source_backend,
        conversations=[_dc_to_dict(c) for c in conversations],
        messages=messages,
        memory_facts=facts,
        rolling_context=rolling_ctx,
        memory_embeddings=embeddings,
        memory_summaries=summaries,
        personas=personas,
        persona_assignments=assignments,
        persona_examples=examples,
        tasks=tasks,
        watches=watches,
        audit_entries=audit_entries,
        subscriptions=[_dc_to_dict(s) for s in subscriptions],
        subscription_events=sub_events,
        owner_notifications=[_dc_to_dict(n) for n in notifications],
    )
    snapshot.checksum_sha256 = snapshot.compute_checksum()
    return snapshot


def write_snapshot_file(
    snapshot: StorageSnapshot,
    output_path: Path,
    *,
    master_key: bytes | None = None,
) -> Path:
    """Serialize *snapshot* to disk, optionally wrapped in a ``TGENC1`` encrypted envelope."""
    if not snapshot.checksum_sha256:
        snapshot = snapshot.model_copy(update={"checksum_sha256": snapshot.compute_checksum()})
    payload = snapshot.model_dump_json(indent=2).encode("utf-8")
    if master_key is not None:
        blob = encrypt_bytes(payload, master_key=master_key, domain=KeyDomain.BACKUP)
        write_private_file(output_path, blob)
    else:
        write_private_file(output_path, payload)
    return output_path


def read_snapshot_file(
    path: Path,
    *,
    master_key: bytes | None = None,
) -> StorageSnapshot:
    """Load and verify integrity/checksum of a plaintext or encrypted storage snapshot."""
    if not path.exists():
        raise StorageError(f"Snapshot file does not exist: {path}")
    raw = path.read_bytes()
    if raw.startswith(ENVELOPE_MAGIC):
        if master_key is None:
            raise CryptoError("Master key is required to read an encrypted snapshot.")
        raw = decrypt_bytes(raw, master_key=master_key, domain=KeyDomain.BACKUP)
    try:
        snapshot = StorageSnapshot.model_validate_json(raw.decode("utf-8"))
    except Exception as exc:
        raise StorageError(f"Invalid snapshot payload: {exc}") from exc

    if snapshot.format_version != SNAPSHOT_FORMAT_VERSION:
        raise StorageError(f"Unsupported snapshot format_version: {snapshot.format_version}")
    expected = snapshot.compute_checksum()
    if not snapshot.checksum_sha256 or not hmac.compare_digest(snapshot.checksum_sha256, expected):
        raise StorageError("Snapshot checksum verification failed.")
    return snapshot


async def _clear_storage_tables(target: Storage) -> None:
    if hasattr(target, "execute"):
        exec_fn = target.execute
        for table in (
            "owner_notifications",
            "subscription_events",
            "event_subscriptions",
            "audit_log",
            "chat_watches",
            "task_runs",
            "scheduled_tasks",
            "persona_examples",
            "persona_assignments",
            "personas",
            "memory_summaries",
            "memory_embeddings",
            "memory_context_entries",
            "memory_facts",
            "messages",
            "conversations",
        ):
            await exec_fn(f"DELETE FROM {table}")  # noqa: S608


async def _apply_snapshot_records(target: Storage, snapshot: StorageSnapshot) -> dict[str, int]:
    counts: dict[str, int] = {}

    for row in snapshot.conversations:
        await target.conversations.create_conversation(
            Conversation(
                id=str(row["id"]),
                title=str(row.get("title", "")),
                account_id=str(row.get("account_id", "default")),
                created_at=_require_dt(row["created_at"]),
                updated_at=_require_dt(row["updated_at"]),
                metadata=dict(row.get("metadata") or {}),
            )
        )
    counts["conversations"] = len(snapshot.conversations)

    for row in snapshot.messages:
        await target.conversations.add_message(
            StoredMessage(
                id=str(row["id"]),
                conversation_id=str(row["conversation_id"]),
                role=MessageRole(str(row["role"])),
                content=dict(row.get("content") or {}),
                created_at=_require_dt(row["created_at"]),
                token_estimate=int(row.get("token_estimate", 0)),
            )
        )
    counts["messages"] = len(snapshot.messages)

    for row in snapshot.memory_facts:
        await target.memory.put(
            MemoryFact(
                id=str(row["id"]),
                key=str(row["key"]),
                value=str(row["value"]),
                category=str(row.get("category", "general")),
                source=str(row.get("source", "agent")),
                created_at=_require_dt(row["created_at"]),
                updated_at=_require_dt(row["updated_at"]),
                scope_key=str(row["scope_key"]),
                profile_id=str(row.get("profile_id", "default")),
                account_id=str(row.get("account_id", "default")),
                chat_id=str(row["chat_id"]) if row.get("chat_id") is not None else None,
                participant_id=(
                    str(row["participant_id"]) if row.get("participant_id") is not None else None
                ),
                kind=MemoryKind(str(row.get("kind", "fact"))),
                provenance_ref=str(row.get("provenance_ref", "")),
                consent_ref=str(row["consent_ref"]) if row.get("consent_ref") is not None else None,
                expires_at=_parse_dt(row.get("expires_at")),
                quarantined=bool(row.get("quarantined", False)),
                embedding_version=(
                    str(row["embedding_version"])
                    if row.get("embedding_version") is not None
                    else None
                ),
            )
        )
    counts["memory_facts"] = len(snapshot.memory_facts)

    for row in snapshot.rolling_context:
        await target.memory.append_context(
            RollingContextEntry(
                id=str(row["id"]),
                scope_key=str(row["scope_key"]),
                profile_id=str(row.get("profile_id", "default")),
                account_id=str(row.get("account_id", "default")),
                chat_id=str(row.get("chat_id", "")),
                participant_id=(
                    str(row["participant_id"]) if row.get("participant_id") is not None else None
                ),
                dedup_key=str(row.get("dedup_key", "")),
                content=str(row.get("content", "")),
                provenance_ref=str(row.get("provenance_ref", "")),
                consent_ref=str(row["consent_ref"]) if row.get("consent_ref") is not None else None,
                created_at=_require_dt(row["created_at"]),
                expires_at=_parse_dt(row.get("expires_at")),
            )
        )
    counts["rolling_context"] = len(snapshot.rolling_context)

    for row in snapshot.memory_embeddings:
        raw_vec = row.get("vector_json", row.get("vector", []))
        vec = json.loads(raw_vec) if isinstance(raw_vec, str) else list(raw_vec)
        await target.memory.upsert_embedding(
            MemoryEmbedding(
                fact_id=str(row["fact_id"]),
                scope_key=str(row["scope_key"]),
                embedding_version=str(row["embedding_version"]),
                content_hash=str(row["content_hash"]),
                dimensions=int(row["dimensions"]),
                vector=[float(x) for x in vec],
                updated_at=_require_dt(row["updated_at"]),
            )
        )
    counts["memory_embeddings"] = len(snapshot.memory_embeddings)

    for row in snapshot.memory_summaries:
        raw_fids = row.get("source_fact_ids", [])
        raw_crefs = row.get("source_consent_refs", [])
        fids = json.loads(raw_fids) if isinstance(raw_fids, str) else list(raw_fids)
        crefs = json.loads(raw_crefs) if isinstance(raw_crefs, str) else list(raw_crefs)
        await target.memory.put_summary(
            MemorySummary(
                id=str(row["id"]),
                scope_key=str(row["scope_key"]),
                profile_id=str(row.get("profile_id", "default")),
                account_id=str(row.get("account_id", "default")),
                chat_id=str(row["chat_id"]) if row.get("chat_id") is not None else None,
                participant_id=(
                    str(row["participant_id"]) if row.get("participant_id") is not None else None
                ),
                summary_text=str(row.get("summary_text", "")),
                source_fact_ids=[str(x) for x in fids],
                source_consent_refs=[str(x) for x in crefs],
                status=SummaryStatus(str(row.get("status", "active"))),
                invalidation_reason=(
                    str(row["invalidation_reason"])
                    if row.get("invalidation_reason") is not None
                    else None
                ),
                created_at=_require_dt(row["created_at"]),
                updated_at=_require_dt(row["updated_at"]),
            )
        )
    counts["memory_summaries"] = len(snapshot.memory_summaries)

    for row in snapshot.personas:
        await target.personas.save_profile(
            PersonaProfile(
                persona_id=str(row["persona_id"]),
                version=int(row["version"]),
                name=str(row["name"]),
                role_description=str(row.get("role_description", "")),
                style_rules=str(row.get("style_rules", "")),
                tone=str(row.get("tone", "")),
                conversation_language=str(row.get("conversation_language", "ru")),
                status=PersonaStatus(str(row.get("status", "active"))),
                created_by=str(row.get("created_by", "owner")),
                created_at=_require_dt(row["created_at"]),
                updated_at=_require_dt(row["updated_at"]),
            )
        )
    counts["personas"] = len(snapshot.personas)

    for row in snapshot.persona_assignments:
        await target.personas.assign(
            PersonaAssignment(
                scope_key=str(row["scope_key"]),
                persona_id=str(row["persona_id"]),
                persona_version=(
                    int(row["persona_version"]) if row.get("persona_version") is not None else None
                ),
                override_style=(
                    str(row["override_style"]) if row.get("override_style") is not None else None
                ),
                override_language=(
                    str(row["override_language"])
                    if row.get("override_language") is not None
                    else None
                ),
                assigned_by=str(row.get("assigned_by", "owner")),
                assigned_at=_require_dt(row["assigned_at"]),
            )
        )
    counts["persona_assignments"] = len(snapshot.persona_assignments)

    for row in snapshot.persona_examples:
        await target.personas.add_example(
            PersonaExample(
                example_id=str(row["example_id"]),
                persona_id=str(row["persona_id"]),
                scope_key=str(row["scope_key"]),
                user_input=str(row["user_input"]),
                assistant_reply=str(row["assistant_reply"]),
                source=ExampleSource(str(row["source"])),
                consent_ref=str(row["consent_ref"]) if row.get("consent_ref") is not None else None,
                created_at=_require_dt(row["created_at"]),
            )
        )
    counts["persona_examples"] = len(snapshot.persona_examples)

    for row in snapshot.tasks:
        await target.tasks.create(
            ScheduledTask(
                id=str(row["id"]),
                name=str(row["name"]),
                prompt=str(row["prompt"]),
                kind=ScheduleKind(str(row["kind"])),
                expression=str(row["expression"]),
                timezone=str(row.get("timezone", "UTC")),
                enabled=bool(row.get("enabled", True)),
                next_run_at=_parse_dt(row.get("next_run_at")),
                last_run_at=_parse_dt(row.get("last_run_at")),
                last_status=(
                    TaskStatus(str(row["last_status"]))
                    if row.get("last_status") is not None
                    else None
                ),
                last_error=str(row["last_error"]) if row.get("last_error") is not None else None,
                run_count=int(row.get("run_count", 0)),
                created_at=_require_dt(row["created_at"]),
                owner=str(row.get("owner", "owner")),
                account_id=str(row.get("account_id", "default")),
                scope_key=str(row.get("scope_key", "")),
                revision=int(row.get("revision", 0)),
                lease_owner=(
                    str(row["lease_owner"]) if row.get("lease_owner") is not None else None
                ),
                lease_until=_parse_dt(row.get("lease_until")),
                attempt=int(row.get("attempt", 0)),
                max_attempts=int(row.get("max_attempts", 3)),
                idempotency_key=(
                    str(row["idempotency_key"]) if row.get("idempotency_key") is not None else None
                ),
                effect_dispatched=bool(row.get("effect_dispatched", False)),
                cancelled_at=_parse_dt(row.get("cancelled_at")),
                cancelled_by=(
                    str(row["cancelled_by"]) if row.get("cancelled_by") is not None else None
                ),
                expires_at=_parse_dt(row.get("expires_at")),
                consent_ref=str(row["consent_ref"]) if row.get("consent_ref") is not None else None,
                metadata=dict(row.get("metadata") or {}),
            )
        )
    counts["tasks"] = len(snapshot.tasks)

    for row in snapshot.watches:
        await target.watches.create(
            ChatWatch(
                id=str(row["id"]),
                chat_id=int(row["chat_id"]),
                account_id=str(row.get("account_id", "default")),
                chat_title=str(row.get("chat_title", "")),
                instruction=str(row.get("instruction", "")),
                senders=[int(s) for s in (row.get("senders") or [])],
                enabled=bool(row.get("enabled", True)),
                created_at=_require_dt(row["created_at"]),
                expires_at=_parse_dt(row.get("expires_at")),
                max_replies=int(row.get("max_replies", 20)),
                reply_count=int(row.get("reply_count", 0)),
                last_reply_at=_parse_dt(row.get("last_reply_at")),
                stopped_because=(
                    str(row["stopped_because"]) if row.get("stopped_because") is not None else None
                ),
                metadata=dict(row.get("metadata") or {}),
            )
        )
    counts["watches"] = len(snapshot.watches)

    for row in snapshot.audit_entries:
        await target.audit.record(
            AuditEntry(
                id=str(row["id"]),
                run_id=str(row["run_id"]),
                conversation_id=(
                    str(row["conversation_id"]) if row.get("conversation_id") is not None else None
                ),
                account_id=str(row.get("account_id", "default")),
                timestamp=_require_dt(row["timestamp"]),
                method=str(row["method"]),
                risk=str(row["risk"]),
                decision=str(row["decision"]),
                target=str(row["target"]) if row.get("target") is not None else None,
                argument_digest=str(row.get("argument_digest", "")),
                argument_preview=(
                    str(row["argument_preview"])
                    if row.get("argument_preview") is not None
                    else None
                ),
                succeeded=bool(row.get("succeeded", True)),
                error=str(row["error"]) if row.get("error") is not None else None,
                duration_ms=float(row.get("duration_ms", 0.0)),
                suspicion=float(row.get("suspicion", 0.0)),
                origin=str(row.get("origin", "tool")),
            )
        )
    counts["audit_entries"] = len(snapshot.audit_entries)

    for row in snapshot.subscriptions:
        await target.subscriptions.create(
            EventSubscription(
                id=str(row["id"]),
                scope_key=str(row["scope_key"]),
                account_id=str(row.get("account_id", "default")),
                chat_id=int(row["chat_id"]),
                owner=str(row.get("owner", "owner")),
                event_type=str(row.get("event_type", "channel_post")),
                filter_terms=[str(t) for t in (row.get("filter_terms") or [])],
                filter_enabled=bool(row.get("filter_enabled", True)),
                enabled=bool(row.get("enabled", False)),
                cursor_message_id=int(row.get("cursor_message_id", 0)),
                last_event_at=_parse_dt(row.get("last_event_at")),
                expires_at=_parse_dt(row.get("expires_at")),
                quota_limit=int(row.get("quota_limit", 50)),
                quota_used=int(row.get("quota_used", 0)),
                paused=bool(row.get("paused", False)),
                pause_reason=(
                    str(row["pause_reason"]) if row.get("pause_reason") is not None else None
                ),
                digest_mode=bool(row.get("digest_mode", False)),
                draft_allowed=bool(row.get("draft_allowed", False)),
                consent_ref=str(row["consent_ref"]) if row.get("consent_ref") is not None else None,
                created_at=_require_dt(row["created_at"]),
                updated_at=_require_dt(row["updated_at"]),
            )
        )
    counts["subscriptions"] = len(snapshot.subscriptions)

    for row in snapshot.subscription_events:
        await target.subscriptions.claim_event(
            SubscriptionEventRecord(
                id=str(row["id"]),
                subscription_id=str(row["subscription_id"]),
                scope_key=str(row["scope_key"]),
                event_key=str(row["event_key"]),
                message_id=int(row["message_id"]),
                matched_term=(
                    str(row["matched_term"]) if row.get("matched_term") is not None else None
                ),
                state=SubscriptionEventState(str(row.get("state", "claimed"))),
                summary_text=(
                    str(row["summary_text"]) if row.get("summary_text") is not None else None
                ),
                draft_text=str(row["draft_text"]) if row.get("draft_text") is not None else None,
                created_at=_require_dt(row["created_at"]),
                updated_at=_require_dt(row["updated_at"]),
            )
        )
    counts["subscription_events"] = len(snapshot.subscription_events)

    for row in snapshot.owner_notifications:
        await target.notifications.enqueue(
            OwnerNotification(
                id=str(row["id"]),
                subscription_id=(
                    str(row["subscription_id"]) if row.get("subscription_id") is not None else None
                ),
                scope_key=str(row["scope_key"]),
                recipient_id=int(row["recipient_id"]),
                dedup_key=str(row["dedup_key"]),
                event_type=str(row.get("event_type", "channel_post")),
                title_ru=str(row.get("title_ru", "")),
                body_ru=str(row.get("body_ru", "")),
                state=NotificationState(str(row.get("state", "pending"))),
                attempts=int(row.get("attempts", 0)),
                max_attempts=int(row.get("max_attempts", 3)),
                effect_dispatched=bool(row.get("effect_dispatched", False)),
                expires_at=_parse_dt(row.get("expires_at")),
                next_attempt_at=_parse_dt(row.get("next_attempt_at")),
                last_error=str(row["last_error"]) if row.get("last_error") is not None else None,
                created_at=_require_dt(row["created_at"]),
                updated_at=_require_dt(row["updated_at"]),
                sent_at=_parse_dt(row.get("sent_at")),
            )
        )
    counts["owner_notifications"] = len(snapshot.owner_notifications)

    return counts


async def import_storage_snapshot(
    target: Storage,
    snapshot: StorageSnapshot,
    *,
    rollback_dir: Path | None = None,
    master_key: bytes | None = None,
    clear_existing: bool = False,
) -> MigrationImportResult:
    """Import *snapshot* into *target* after capturing a pre-import rollback snapshot."""
    rollback_path: Path | None = None
    if rollback_dir is not None:
        await asyncio.to_thread(rollback_dir.mkdir, parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        ext = "tgenc" if master_key is not None else "json"
        rollback_path = rollback_dir / f"pre-import-rollback-{stamp}.{ext}"
        prior = await export_storage_snapshot(target, source_backend="pre-import")
        write_snapshot_file(prior, rollback_path, master_key=master_key)

    if snapshot.format_version != SNAPSHOT_FORMAT_VERSION:
        raise StorageError(f"Unsupported snapshot format_version: {snapshot.format_version}")
    if snapshot.schema_version < 1 or snapshot.schema_version > MAX_SUPPORTED_SCHEMA_VERSION:
        raise StorageError(f"Unsupported snapshot schema_version: {snapshot.schema_version}")
    if snapshot.checksum_sha256:
        expected = snapshot.compute_checksum()
        if not hmac.compare_digest(snapshot.checksum_sha256, expected):
            raise StorageError("Snapshot checksum verification failed.")

    try:
        if clear_existing:
            await _clear_storage_tables(target)
        counts = await _apply_snapshot_records(target, snapshot)
    except Exception as exc:
        if rollback_path is not None and rollback_path.exists():
            prior_snap = read_snapshot_file(rollback_path, master_key=master_key)
            await _clear_storage_tables(target)
            await _apply_snapshot_records(target, prior_snap)
        raise StorageError(f"Storage import failed and was rolled back: {exc}") from exc

    return MigrationImportResult(rollback_path=rollback_path, imported_counts=counts)


async def rollback_storage_import(
    target: Storage,
    rollback_path: Path,
    *,
    master_key: bytes | None = None,
) -> MigrationImportResult:
    """Restore *target* to the state captured in *rollback_path*."""
    snap = read_snapshot_file(rollback_path, master_key=master_key)
    await _clear_storage_tables(target)
    counts = await _apply_snapshot_records(target, snap)
    return MigrationImportResult(rollback_path=rollback_path, imported_counts=counts)
