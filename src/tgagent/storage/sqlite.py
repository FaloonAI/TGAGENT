"""SQLite persistence.

One connection, guarded by an ``asyncio.Lock`` for writes. That matches SQLite's
actual concurrency model — a single writer — rather than pretending otherwise
and discovering it under load. WAL mode keeps reads from blocking on the writer.

Everything here implements the protocols in :mod:`tgagent.storage.base`; nothing
outside this module should import it directly except the composition root.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Self

import aiosqlite

from tgagent.errors import MigrationError, StorageError
from tgagent.observability.logging import get_logger
from tgagent.persona.models import (
    ExampleSource,
    PersonaAssignment,
    PersonaExample,
    PersonaProfile,
    PersonaStatus,
)
from tgagent.security.consent import ConsentStore
from tgagent.storage.migrations import MIGRATIONS, SCHEMA_VERSION
from tgagent.storage.models import (
    AuditEntry,
    ChatWatch,
    Conversation,
    EventSubscription,
    MemoryEmbedding,
    MemoryFact,
    MemoryKind,
    MemoryScope,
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
    build_memory_scope_key,
)

log = get_logger(__name__)


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat()


def _parse_dt(value: str | None) -> datetime | None:
    if value is None:
        return None
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _require_dt(value: str | None) -> datetime:
    parsed = _parse_dt(value)
    if parsed is None:
        raise StorageError("Expected a timestamp column to be non-null.")
    return parsed


def _json_loads(value: str | None) -> dict[str, Any]:
    if not value:
        return {}
    try:
        loaded = json.loads(value)
    except json.JSONDecodeError as exc:
        raise StorageError(f"Corrupt JSON column: {exc}") from exc
    return loaded if isinstance(loaded, dict) else {}


def _row_str(row: aiosqlite.Row, key: str, default: str = "default") -> str:
    try:
        val = row[key]
    except (IndexError, KeyError):
        return default
    return str(val) if val is not None else default


def _prune_expired_media(media_dir: Path, cutoff_epoch: float) -> int:
    if not media_dir.exists():
        return 0
    pruned = 0
    for item in media_dir.rglob("*"):
        if item.is_file():
            try:
                if item.stat().st_mtime < cutoff_epoch:
                    item.unlink()
                    pruned += 1
            except OSError:
                continue
    return pruned


class SQLiteStorage:
    """Concrete :class:`~tgagent.storage.base.Storage` backed by SQLite."""

    def __init__(self, path: Path, *, busy_timeout_ms: int = 5000) -> None:
        self._path = Path(path)
        self._busy_timeout_ms = busy_timeout_ms
        self._db: aiosqlite.Connection | None = None
        self._write_lock = asyncio.Lock()

        self.conversations = _ConversationRepo(self)
        self.memory = _MemoryRepo(self)
        self.tasks = _TaskRepo(self)
        self.watches = _WatchRepo(self)
        self.audit = _AuditRepo(self)
        self.personas = _PersonaRepo(self)
        self.subscriptions = _SubscriptionRepo(self)
        self.notifications = _NotificationRepo(self)

    # ------------------------------------------------------------ lifecycle --
    async def connect(self) -> None:
        if self._db is not None:
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self._db = await aiosqlite.connect(self._path, isolation_level=None)
        except Exception as exc:
            raise StorageError(f"Cannot open database at {self._path}: {exc}") from exc

        # Everything past the open has to leave the connection closed if it
        # fails. aiosqlite runs each connection on its own *non-daemon* thread, so
        # a leaked connection does not merely leak a file handle — it keeps the
        # interpreter alive at shutdown. A refused migration would otherwise print
        # its error and then hang the process instead of exiting, and because
        # __aenter__ raised, __aexit__ never runs to clean up either.
        try:
            self._db.row_factory = aiosqlite.Row
            await self._db.execute("PRAGMA journal_mode=WAL")
            await self._db.execute("PRAGMA foreign_keys=ON")
            await self._db.execute("PRAGMA synchronous=NORMAL")
            await self._db.execute(f"PRAGMA busy_timeout={int(self._busy_timeout_ms)}")
            await self._migrate()
        except BaseException:
            database, self._db = self._db, None
            with contextlib.suppress(Exception):
                await database.close()
            raise
        log.info("storage.connected", path=str(self._path), schema_version=SCHEMA_VERSION)

    async def purge_chat(self, chat_id: int | str) -> dict[str, int]:
        """Delete or disable persisted state scoped to *chat_id*."""
        chat_int = int(chat_id)
        watches_deleted = await self.execute_returning_rowcount(
            "DELETE FROM chat_watches WHERE chat_id = ?", (chat_int,)
        )
        memory_deleted = await self.execute_returning_rowcount(
            "DELETE FROM memory_facts WHERE chat_id = ? OR source = ? OR source LIKE ? OR key LIKE ?",
            (str(chat_int), str(chat_int), f"%chat/{chat_int}%", f"chat:{chat_int}:%"),
        )
        memory_deleted += await self.execute_returning_rowcount(
            "DELETE FROM memory_context_entries WHERE chat_id = ?",
            (str(chat_int),),
        )
        memory_deleted += await self.execute_returning_rowcount(
            "DELETE FROM memory_summaries WHERE chat_id = ?",
            (str(chat_int),),
        )
        tasks_disabled = 0
        for task in await self.tasks.list_all(enabled_only=True):
            task_chat = task.metadata.get("chat_id")
            if task_chat is not None and str(task_chat).strip() == str(chat_int):
                task.enabled = False
                await self.tasks.update(task)
                tasks_disabled += 1
        return {
            "watches": watches_deleted,
            "memory": memory_deleted,
            "tasks_disabled": tasks_disabled,
        }

    async def enforce_retention(
        self,
        *,
        audit_retention_days: int = 90,
        media_dir: Path | None = None,
        media_retention_days: int = 7,
        now: datetime | None = None,
    ) -> dict[str, int]:
        """Prune expired audit log rows and downloaded media files."""
        current = now or datetime.now(UTC)
        audit_pruned = 0
        if audit_retention_days > 0:
            cutoff = current - timedelta(days=audit_retention_days)
            audit_pruned = await self.audit.prune(cutoff)

        media_pruned = 0
        if media_dir is not None and media_retention_days > 0:
            cutoff_epoch = (current - timedelta(days=media_retention_days)).timestamp()
            media_pruned = await asyncio.to_thread(_prune_expired_media, media_dir, cutoff_epoch)

        return {"audit_pruned": audit_pruned, "media_pruned": media_pruned}

    async def close(self) -> None:
        if self._db is not None:
            with contextlib.suppress(Exception):
                await self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            await self._db.close()
            self._db = None
            if os.name != "nt":
                for candidate in (
                    self._path,
                    Path(f"{self._path}-wal"),
                    Path(f"{self._path}-shm"),
                ):
                    if candidate.exists():
                        with contextlib.suppress(OSError):
                            candidate.chmod(0o600)

    async def __aenter__(self) -> Self:
        await self.connect()
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.close()

    # ------------------------------------------------------------ internals --
    @property
    def write_lock(self) -> asyncio.Lock:
        return self._write_lock

    @property
    def db(self) -> aiosqlite.Connection:
        if self._db is None:
            raise StorageError("Storage is not connected. Call connect() first.")
        return self._db

    async def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        async with self._write_lock:
            await self.db.execute(sql, params)

    async def execute_returning_rowcount(self, sql: str, params: tuple[Any, ...] = ()) -> int:
        async with self._write_lock:
            cursor = await self.db.execute(sql, params)
            return cursor.rowcount

    async def query(self, sql: str, params: tuple[Any, ...] = ()) -> list[aiosqlite.Row]:
        cursor = await self.db.execute(sql, params)
        try:
            return list(await cursor.fetchall())
        finally:
            await cursor.close()

    async def query_one(self, sql: str, params: tuple[Any, ...] = ()) -> aiosqlite.Row | None:
        rows = await self.query(sql, params)
        return rows[0] if rows else None

    async def _migrate(self) -> None:
        row = await self.query_one("PRAGMA user_version")
        current = int(row[0]) if row else 0
        if current > SCHEMA_VERSION:
            raise MigrationError(
                f"Database schema version {current} is newer than this build supports "
                f"({SCHEMA_VERSION}). Upgrade tgagent or point at a different database."
            )
        for version, description, statements in MIGRATIONS:
            if version <= current:
                continue
            log.info("storage.migrating", version=version, description=description)
            async with self._write_lock:
                await self.db.execute("BEGIN")
                try:
                    for statement in statements:
                        await self.db.execute(statement)
                    await self.db.execute(f"PRAGMA user_version={version}")
                    await self.db.execute("COMMIT")
                except Exception as exc:
                    await self.db.execute("ROLLBACK")
                    raise MigrationError(
                        f"Migration {version} ({description}) failed: {exc}"
                    ) from exc


# ------------------------------------------------------------ conversations --
class _ConversationRepo:
    def __init__(self, store: SQLiteStorage) -> None:
        self._s = store

    async def create_conversation(self, conversation: Conversation) -> Conversation:
        await self._s.execute(
            "INSERT INTO conversations (id, title, account_id, created_at, updated_at, metadata) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                conversation.id,
                conversation.title,
                conversation.account_id,
                _iso(conversation.created_at),
                _iso(conversation.updated_at),
                json.dumps(conversation.metadata),
            ),
        )
        return conversation

    async def get_conversation(self, conversation_id: str) -> Conversation | None:
        row = await self._s.query_one(
            "SELECT * FROM conversations WHERE id = ?", (conversation_id,)
        )
        return self._row_to_conversation(row) if row else None

    async def list_conversations(
        self, *, limit: int = 20, offset: int = 0, account_id: str | None = None
    ) -> list[Conversation]:
        if account_id is None:
            rows = await self._s.query(
                "SELECT * FROM conversations ORDER BY updated_at DESC LIMIT ? OFFSET ?",
                (limit, offset),
            )
        else:
            rows = await self._s.query(
                "SELECT * FROM conversations WHERE account_id = ? "
                "ORDER BY updated_at DESC LIMIT ? OFFSET ?",
                (account_id, limit, offset),
            )
        return [self._row_to_conversation(r) for r in rows]

    async def touch_conversation(self, conversation_id: str, *, title: str | None = None) -> None:
        if title is None:
            await self._s.execute(
                "UPDATE conversations SET updated_at = ? WHERE id = ?",
                (_iso(datetime.now(UTC)), conversation_id),
            )
        else:
            await self._s.execute(
                "UPDATE conversations SET updated_at = ?, title = ? WHERE id = ?",
                (_iso(datetime.now(UTC)), title, conversation_id),
            )

    async def delete_conversation(self, conversation_id: str) -> bool:
        return (
            await self._s.execute_returning_rowcount(
                "DELETE FROM conversations WHERE id = ?", (conversation_id,)
            )
            > 0
        )

    async def add_message(self, message: StoredMessage) -> StoredMessage:
        await self._s.execute(
            "INSERT INTO messages (id, conversation_id, role, content, created_at, token_estimate) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                message.id,
                message.conversation_id,
                message.role.value,
                json.dumps(message.content),
                _iso(message.created_at),
                message.token_estimate,
            ),
        )
        return message

    async def get_messages(
        self, conversation_id: str, *, limit: int | None = None
    ) -> list[StoredMessage]:
        # Ordering by rowid rather than created_at: two turns can share a
        # timestamp, and insertion order is the truth we care about.
        if limit is None:
            rows = await self._s.query(
                "SELECT * FROM messages WHERE conversation_id = ? ORDER BY rowid",
                (conversation_id,),
            )
        else:
            # `rowid` must be projected explicitly: `SELECT *` omits it, so the
            # outer ORDER BY would have no such column to sort on.
            rows = await self._s.query(
                "SELECT * FROM (SELECT rowid AS _seq, * FROM messages "
                "WHERE conversation_id = ? ORDER BY rowid DESC LIMIT ?) ORDER BY _seq",
                (conversation_id, limit),
            )
        return [self._row_to_message(r) for r in rows]

    @staticmethod
    def _row_to_conversation(row: aiosqlite.Row) -> Conversation:
        return Conversation(
            id=row["id"],
            title=row["title"],
            account_id=_row_str(row, "account_id"),
            created_at=_require_dt(row["created_at"]),
            updated_at=_require_dt(row["updated_at"]),
            metadata=_json_loads(row["metadata"]),
        )

    @staticmethod
    def _row_to_message(row: aiosqlite.Row) -> StoredMessage:
        return StoredMessage(
            id=row["id"],
            conversation_id=row["conversation_id"],
            role=MessageRole(row["role"]),
            content=_json_loads(row["content"]),
            created_at=_require_dt(row["created_at"]),
            token_estimate=int(row["token_estimate"]),
        )


# -------------------------------------------------------------------- memory --
def _effective_scope(scope: MemoryScope | None) -> MemoryScope:
    return scope if scope is not None else MemoryScope()


def _is_expired(expires_at: datetime | None, current: datetime) -> bool:
    if expires_at is None:
        return False
    exp = expires_at if expires_at.tzinfo is not None else expires_at.replace(tzinfo=UTC)
    return current >= exp


def _consent_permits(
    consent_store: ConsentStore | None,
    consent_ref: str | None,
    scope: MemoryScope,
    current: datetime,
) -> bool:
    if consent_store is None or not consent_ref:
        return True
    record = consent_store.get(consent_ref)
    if record is None or not record.is_active(now=current):
        return False
    allowed, _reason = record.permits(
        actor_id=scope.participant_id,
        chat_id=scope.chat_id,
        purpose="memory",
        profile_id=scope.profile_id,
        account_id=scope.account_id,
        now=current,
    )
    return allowed


class _MemoryRepo:
    def __init__(self, store: SQLiteStorage) -> None:
        self._s = store

    async def put(self, fact: MemoryFact) -> MemoryFact:
        fact.updated_at = datetime.now(UTC)
        if not fact.scope_key:
            fact.scope_key = build_memory_scope_key(
                profile_id=fact.profile_id,
                account_id=fact.account_id,
                chat_id=fact.chat_id,
                participant_id=fact.participant_id,
            )
        await self._s.execute(
            "INSERT INTO memory_facts ("
            "id, key, value, category, source, created_at, updated_at, "
            "scope_key, profile_id, account_id, chat_id, participant_id, "
            "kind, provenance_ref, consent_ref, expires_at, quarantined, embedding_version"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(scope_key, key) DO UPDATE SET "
            "value=excluded.value, category=excluded.category, source=excluded.source, "
            "updated_at=excluded.updated_at, kind=excluded.kind, "
            "provenance_ref=excluded.provenance_ref, consent_ref=excluded.consent_ref, "
            "expires_at=excluded.expires_at, quarantined=excluded.quarantined, "
            "embedding_version=excluded.embedding_version",
            (
                fact.id,
                fact.key,
                fact.value,
                fact.category,
                fact.source,
                _iso(fact.created_at),
                _iso(fact.updated_at),
                fact.scope_key,
                fact.profile_id,
                fact.account_id,
                fact.chat_id,
                fact.participant_id,
                fact.kind.value,
                fact.provenance_ref,
                fact.consent_ref,
                _iso(fact.expires_at),
                1 if fact.quarantined else 0,
                fact.embedding_version,
            ),
        )
        return fact

    async def get(
        self,
        key: str,
        *,
        scope: MemoryScope | None = None,
        now: datetime | None = None,
        consent_store: ConsentStore | None = None,
    ) -> MemoryFact | None:
        eff = _effective_scope(scope)
        current = now or datetime.now(UTC)
        row = await self._s.query_one(
            "SELECT * FROM memory_facts WHERE scope_key = ? AND key = ? AND quarantined = 0",
            (eff.scope_key, key),
        )
        if not row:
            return None
        fact = self._row_to_fact(row)
        if _is_expired(fact.expires_at, current):
            return None
        if not _consent_permits(consent_store, fact.consent_ref, eff, current):
            return None
        return fact

    async def search(
        self,
        query: str,
        *,
        scope: MemoryScope | None = None,
        limit: int = 20,
        now: datetime | None = None,
        consent_store: ConsentStore | None = None,
    ) -> list[MemoryFact]:
        eff = _effective_scope(scope)
        current = now or datetime.now(UTC)
        pattern = f"%{query.strip()}%"
        rows = await self._s.query(
            "SELECT * FROM memory_facts "
            "WHERE scope_key = ? AND quarantined = 0 AND (key LIKE ? OR value LIKE ?) "
            "ORDER BY updated_at DESC LIMIT ?",
            (eff.scope_key, pattern, pattern, limit),
        )
        return self._filter_facts(rows, eff, current, consent_store)

    async def list_all(
        self,
        *,
        category: str | None = None,
        scope: MemoryScope | None = None,
        limit: int = 200,
        now: datetime | None = None,
        consent_store: ConsentStore | None = None,
    ) -> list[MemoryFact]:
        eff = _effective_scope(scope)
        current = now or datetime.now(UTC)
        if category:
            rows = await self._s.query(
                "SELECT * FROM memory_facts "
                "WHERE scope_key = ? AND quarantined = 0 AND category = ? "
                "ORDER BY updated_at DESC LIMIT ?",
                (eff.scope_key, category, limit),
            )
        else:
            rows = await self._s.query(
                "SELECT * FROM memory_facts "
                "WHERE scope_key = ? AND quarantined = 0 "
                "ORDER BY updated_at DESC LIMIT ?",
                (eff.scope_key, limit),
            )
        return self._filter_facts(rows, eff, current, consent_store)

    async def delete(self, key: str, *, scope: MemoryScope | None = None) -> bool:
        eff = _effective_scope(scope)
        row = await self._s.query_one(
            "SELECT id FROM memory_facts WHERE scope_key = ? AND key = ?",
            (eff.scope_key, key),
        )
        if not row:
            return False
        fact_id = str(row["id"])
        deleted = await self._s.execute_returning_rowcount(
            "DELETE FROM memory_facts WHERE id = ?",
            (fact_id,),
        )
        if deleted > 0:
            await self.delete_embedding(fact_id)
            await self.invalidate_summaries(fact_id=fact_id, reason="source_deleted")
        return deleted > 0

    async def list_quarantined(self, *, limit: int = 200) -> list[MemoryFact]:
        rows = await self._s.query(
            "SELECT * FROM memory_facts WHERE quarantined = 1 ORDER BY updated_at DESC LIMIT ?",
            (limit,),
        )
        return [self._row_to_fact(r) for r in rows]

    async def assign_scope(
        self, fact_id: str, scope: MemoryScope, *, consent_ref: str | None = None
    ) -> MemoryFact | None:
        row = await self._s.query_one("SELECT * FROM memory_facts WHERE id = ?", (fact_id,))
        if not row:
            return None
        updated_at = datetime.now(UTC)
        await self._s.execute(
            "UPDATE memory_facts SET scope_key = ?, profile_id = ?, account_id = ?, "
            "chat_id = ?, participant_id = ?, consent_ref = ?, quarantined = 0, updated_at = ? "
            "WHERE id = ?",
            (
                scope.scope_key,
                scope.profile_id,
                scope.account_id,
                scope.chat_id,
                scope.participant_id,
                consent_ref,
                _iso(updated_at),
                fact_id,
            ),
        )
        new_row = await self._s.query_one("SELECT * FROM memory_facts WHERE id = ?", (fact_id,))
        await self.delete_embedding(fact_id)
        return self._row_to_fact(new_row) if new_row else None

    async def delete_by_scope(self, scope: MemoryScope) -> int:
        facts_deleted = await self._s.execute_returning_rowcount(
            "DELETE FROM memory_facts WHERE scope_key = ?", (scope.scope_key,)
        )
        ctx_deleted = await self._s.execute_returning_rowcount(
            "DELETE FROM memory_context_entries WHERE scope_key = ?", (scope.scope_key,)
        )
        await self._s.execute(
            "DELETE FROM memory_embeddings WHERE scope_key = ?", (scope.scope_key,)
        )
        await self._s.execute(
            "DELETE FROM memory_summaries WHERE scope_key = ?", (scope.scope_key,)
        )
        return facts_deleted + ctx_deleted

    async def prune_expired(self, *, now: datetime | None = None) -> int:
        cutoff = _iso(now or datetime.now(UTC))
        facts_pruned = await self._s.execute_returning_rowcount(
            "DELETE FROM memory_facts WHERE expires_at IS NOT NULL AND expires_at <= ?",
            (cutoff,),
        )
        ctx_pruned = await self._s.execute_returning_rowcount(
            "DELETE FROM memory_context_entries WHERE expires_at IS NOT NULL AND expires_at <= ?",
            (cutoff,),
        )
        return facts_pruned + ctx_pruned

    async def append_context(
        self, entry: RollingContextEntry, *, max_entries: int = 20
    ) -> RollingContextEntry:
        if not entry.scope_key:
            entry.scope_key = build_memory_scope_key(
                profile_id=entry.profile_id,
                account_id=entry.account_id,
                chat_id=entry.chat_id,
                participant_id=entry.participant_id,
            )
        dedup_key = entry.dedup_key.strip() or entry.id
        entry.dedup_key = dedup_key
        await self._s.execute(
            "INSERT INTO memory_context_entries ("
            "id, scope_key, profile_id, account_id, chat_id, participant_id, "
            "dedup_key, content, provenance_ref, consent_ref, created_at, expires_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(scope_key, dedup_key) DO UPDATE SET "
            "content=excluded.content, provenance_ref=excluded.provenance_ref, "
            "consent_ref=excluded.consent_ref, created_at=excluded.created_at, "
            "expires_at=excluded.expires_at",
            (
                entry.id,
                entry.scope_key,
                entry.profile_id,
                entry.account_id,
                entry.chat_id,
                entry.participant_id,
                dedup_key,
                entry.content,
                entry.provenance_ref,
                entry.consent_ref,
                _iso(entry.created_at),
                _iso(entry.expires_at),
            ),
        )
        if max_entries > 0:
            await self._s.execute(
                "DELETE FROM memory_context_entries "
                "WHERE scope_key = ? AND id NOT IN ("
                "SELECT id FROM memory_context_entries "
                "WHERE scope_key = ? ORDER BY created_at DESC, rowid DESC LIMIT ?"
                ")",
                (entry.scope_key, entry.scope_key, max_entries),
            )
        return entry

    async def read_conversation_context(
        self,
        *,
        scope: MemoryScope,
        max_chat_entries: int = 20,
        max_participant_entries: int = 10,
        now: datetime | None = None,
        consent_store: ConsentStore | None = None,
    ) -> dict[str, list[RollingContextEntry]]:
        current = now or datetime.now(UTC)
        chat_scope = MemoryScope(
            profile_id=scope.profile_id,
            account_id=scope.account_id,
            chat_id=scope.chat_id,
            participant_id=None,
        )
        chat_entries = await self._load_context_slice(
            chat_scope, limit=max_chat_entries, current=current, consent_store=consent_store
        )
        part_entries: list[RollingContextEntry] = []
        if scope.participant_id is not None:
            part_entries = await self._load_context_slice(
                scope,
                limit=max_participant_entries,
                current=current,
                consent_store=consent_store,
            )
        return {"chat": chat_entries, "participant": part_entries}

    async def _load_context_slice(
        self,
        scope: MemoryScope,
        *,
        limit: int,
        current: datetime,
        consent_store: ConsentStore | None,
    ) -> list[RollingContextEntry]:
        if limit <= 0:
            return []
        rows = await self._s.query(
            "SELECT * FROM memory_context_entries "
            "WHERE scope_key = ? ORDER BY created_at ASC, rowid ASC",
            (scope.scope_key,),
        )
        items: list[RollingContextEntry] = []
        for row in rows:
            entry = self._row_to_context(row)
            if _is_expired(entry.expires_at, current):
                continue
            if not _consent_permits(consent_store, entry.consent_ref, scope, current):
                continue
            items.append(entry)
        return items[-limit:]

    @classmethod
    def _filter_facts(
        cls,
        rows: list[aiosqlite.Row],
        scope: MemoryScope,
        current: datetime,
        consent_store: ConsentStore | None,
    ) -> list[MemoryFact]:
        result: list[MemoryFact] = []
        for row in rows:
            fact = cls._row_to_fact(row)
            if _is_expired(fact.expires_at, current):
                continue
            if not _consent_permits(consent_store, fact.consent_ref, scope, current):
                continue
            result.append(fact)
        return result

    @staticmethod
    def _row_to_fact(row: aiosqlite.Row) -> MemoryFact:
        return MemoryFact(
            id=row["id"],
            key=row["key"],
            value=row["value"],
            category=row["category"],
            source=row["source"],
            created_at=_require_dt(row["created_at"]),
            updated_at=_require_dt(row["updated_at"]),
            scope_key=row["scope_key"],
            profile_id=row["profile_id"],
            account_id=row["account_id"],
            chat_id=row["chat_id"],
            participant_id=row["participant_id"],
            kind=MemoryKind(row["kind"]),
            provenance_ref=row["provenance_ref"],
            consent_ref=row["consent_ref"],
            expires_at=_parse_dt(row["expires_at"]),
            quarantined=bool(row["quarantined"]),
            embedding_version=row["embedding_version"],
        )

    @staticmethod
    def _row_to_context(row: aiosqlite.Row) -> RollingContextEntry:
        return RollingContextEntry(
            id=row["id"],
            scope_key=row["scope_key"],
            profile_id=row["profile_id"],
            account_id=row["account_id"],
            chat_id=row["chat_id"],
            participant_id=row["participant_id"],
            dedup_key=row["dedup_key"],
            content=row["content"],
            provenance_ref=row["provenance_ref"],
            consent_ref=row["consent_ref"],
            created_at=_require_dt(row["created_at"]),
            expires_at=_parse_dt(row["expires_at"]),
        )

    async def upsert_embedding(self, embedding: MemoryEmbedding) -> MemoryEmbedding:
        now = datetime.now(UTC)
        embedding.updated_at = now
        await self._s.execute(
            """
            INSERT INTO memory_embeddings (
                fact_id, scope_key, embedding_version, content_hash,
                dimensions, vector_json, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(fact_id) DO UPDATE SET
                scope_key = excluded.scope_key,
                embedding_version = excluded.embedding_version,
                content_hash = excluded.content_hash,
                dimensions = excluded.dimensions,
                vector_json = excluded.vector_json,
                updated_at = excluded.updated_at
            """,
            (
                embedding.fact_id,
                embedding.scope_key,
                embedding.embedding_version,
                embedding.content_hash,
                embedding.dimensions,
                json.dumps(embedding.vector),
                _iso(now),
            ),
        )
        return embedding

    async def get_embeddings_for_scope(
        self, scope: MemoryScope, *, embedding_version: str | None = None
    ) -> dict[str, MemoryEmbedding]:
        if embedding_version is not None:
            rows = await self._s.query(
                "SELECT * FROM memory_embeddings WHERE scope_key = ? AND embedding_version = ?",
                (scope.scope_key, embedding_version),
            )
        else:
            rows = await self._s.query(
                "SELECT * FROM memory_embeddings WHERE scope_key = ?",
                (scope.scope_key,),
            )
        result: dict[str, MemoryEmbedding] = {}
        for row in rows:
            emb = MemoryEmbedding(
                fact_id=row["fact_id"],
                scope_key=row["scope_key"],
                embedding_version=row["embedding_version"],
                content_hash=row["content_hash"],
                dimensions=int(row["dimensions"]),
                vector=[float(x) for x in json.loads(row["vector_json"])],
                updated_at=_require_dt(row["updated_at"]),
            )
            result[emb.fact_id] = emb
        return result

    async def delete_embedding(self, fact_id: str) -> bool:
        return (
            await self._s.execute_returning_rowcount(
                "DELETE FROM memory_embeddings WHERE fact_id = ?", (fact_id,)
            )
            > 0
        )

    async def put_summary(self, summary: MemorySummary) -> MemorySummary:
        now = datetime.now(UTC)
        summary.updated_at = now
        await self._s.execute(
            """
            INSERT INTO memory_summaries (
                id, scope_key, profile_id, account_id, chat_id, participant_id,
                summary_text, source_fact_ids, source_consent_refs,
                status, invalidation_reason, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(scope_key) DO UPDATE SET
                id = excluded.id,
                summary_text = excluded.summary_text,
                source_fact_ids = excluded.source_fact_ids,
                source_consent_refs = excluded.source_consent_refs,
                status = excluded.status,
                invalidation_reason = excluded.invalidation_reason,
                updated_at = excluded.updated_at
            """,
            (
                summary.id,
                summary.scope_key,
                summary.profile_id,
                summary.account_id,
                summary.chat_id,
                summary.participant_id,
                summary.summary_text,
                json.dumps(summary.source_fact_ids),
                json.dumps(summary.source_consent_refs),
                summary.status.value,
                summary.invalidation_reason,
                _iso(summary.created_at),
                _iso(now),
            ),
        )
        return summary

    async def get_summary(
        self, scope: MemoryScope, *, include_invalidated: bool = False
    ) -> MemorySummary | None:
        row = await self._s.query_one(
            "SELECT * FROM memory_summaries WHERE scope_key = ?",
            (scope.scope_key,),
        )
        if not row:
            return None
        summary = self._row_to_summary(row)
        if not include_invalidated and summary.status != SummaryStatus.ACTIVE:
            return None
        return summary

    async def invalidate_summaries(
        self,
        *,
        scope: MemoryScope | None = None,
        consent_ref: str | None = None,
        fact_id: str | None = None,
        reason: str = "source_revoked",
    ) -> int:
        rows = await self._s.query(
            "SELECT * FROM memory_summaries WHERE status = ?",
            (SummaryStatus.ACTIVE.value,),
        )
        now_iso = _iso(datetime.now(UTC))
        count = 0
        for row in rows:
            summary = self._row_to_summary(row)
            matches = False
            if scope is not None and summary.scope_key == scope.scope_key:
                matches = True
            if consent_ref is not None and consent_ref in summary.source_consent_refs:
                matches = True
            if fact_id is not None and fact_id in summary.source_fact_ids:
                matches = True
            if matches:
                count += await self._s.execute_returning_rowcount(
                    "UPDATE memory_summaries SET status = ?, invalidation_reason = ?, "
                    "updated_at = ? WHERE id = ?",
                    (SummaryStatus.INVALIDATED.value, reason, now_iso, summary.id),
                )
        return count

    async def reset_summary(self, scope: MemoryScope, *, reason: str = "owner_reset") -> bool:
        now_iso = _iso(datetime.now(UTC))
        updated = await self._s.execute_returning_rowcount(
            "UPDATE memory_summaries SET summary_text = '', source_fact_ids = '[]', "
            "source_consent_refs = '[]', status = ?, invalidation_reason = ?, "
            "updated_at = ? WHERE scope_key = ?",
            (SummaryStatus.RESET.value, reason, now_iso, scope.scope_key),
        )
        return updated > 0

    @staticmethod
    def _row_to_summary(row: aiosqlite.Row) -> MemorySummary:
        return MemorySummary(
            id=row["id"],
            scope_key=row["scope_key"],
            profile_id=row["profile_id"],
            account_id=row["account_id"],
            chat_id=row["chat_id"],
            participant_id=row["participant_id"],
            summary_text=row["summary_text"],
            source_fact_ids=list(json.loads(row["source_fact_ids"] or "[]")),
            source_consent_refs=list(json.loads(row["source_consent_refs"] or "[]")),
            status=SummaryStatus(row["status"]),
            invalidation_reason=row["invalidation_reason"],
            created_at=_require_dt(row["created_at"]),
            updated_at=_require_dt(row["updated_at"]),
        )


# --------------------------------------------------------------------- tasks --
class _TaskRepo:
    _COLUMNS = (
        "id, name, prompt, kind, expression, timezone, enabled, next_run_at, "
        "last_run_at, last_status, last_error, run_count, created_at, "
        "owner, account_id, scope_key, revision, lease_owner, lease_until, attempt, max_attempts, "
        "idempotency_key, effect_dispatched, cancelled_at, cancelled_by, expires_at, "
        "consent_ref, metadata"
    )

    def __init__(self, store: SQLiteStorage) -> None:
        self._s = store

    async def create(self, task: ScheduledTask) -> ScheduledTask:
        await self._s.execute(
            # _COLUMNS is a class constant, never user input.
            f"INSERT INTO scheduled_tasks ({self._COLUMNS}) "  # noqa: S608
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            self._to_params(task),
        )
        return task

    async def get(self, task_id: str) -> ScheduledTask | None:
        row = await self._s.query_one("SELECT * FROM scheduled_tasks WHERE id = ?", (task_id,))
        return self._row_to_task(row) if row else None

    async def get_by_name(
        self, name: str, *, account_id: str | None = None
    ) -> ScheduledTask | None:
        if account_id is None:
            row = await self._s.query_one("SELECT * FROM scheduled_tasks WHERE name = ?", (name,))
        else:
            row = await self._s.query_one(
                "SELECT * FROM scheduled_tasks WHERE name = ? AND account_id = ?",
                (name, account_id),
            )
        return self._row_to_task(row) if row else None

    async def list_all(
        self, *, enabled_only: bool = False, account_id: str | None = None
    ) -> list[ScheduledTask]:
        clauses: list[str] = []
        params: list[Any] = []
        if enabled_only:
            clauses.append("enabled = 1")
        if account_id is not None:
            clauses.append("account_id = ?")
            params.append(account_id)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM scheduled_tasks{where} ORDER BY name"  # noqa: S608
        return [self._row_to_task(r) for r in await self._s.query(sql, tuple(params))]

    async def due(
        self, now: datetime, *, limit: int = 10, account_id: str | None = None
    ) -> list[ScheduledTask]:
        if account_id is None:
            rows = await self._s.query(
                "SELECT * FROM scheduled_tasks WHERE enabled = 1 AND next_run_at IS NOT NULL "
                "AND next_run_at <= ? ORDER BY next_run_at LIMIT ?",
                (_iso(now), limit),
            )
        else:
            rows = await self._s.query(
                "SELECT * FROM scheduled_tasks WHERE enabled = 1 AND account_id = ? "
                "AND next_run_at IS NOT NULL AND next_run_at <= ? ORDER BY next_run_at LIMIT ?",
                (account_id, _iso(now), limit),
            )
        return [self._row_to_task(r) for r in rows]

    async def update(self, task: ScheduledTask) -> ScheduledTask:
        await self._s.execute(
            "UPDATE scheduled_tasks SET name=?, prompt=?, kind=?, expression=?, timezone=?, "
            "enabled=?, next_run_at=?, last_run_at=?, last_status=?, last_error=?, run_count=?, "
            "owner=?, account_id=?, scope_key=?, revision=?, lease_owner=?, lease_until=?, attempt=?, "
            "max_attempts=?, idempotency_key=?, effect_dispatched=?, cancelled_at=?, "
            "cancelled_by=?, expires_at=?, consent_ref=?, metadata=? WHERE id=?",
            (
                task.name,
                task.prompt,
                task.kind.value,
                task.expression,
                task.timezone,
                int(task.enabled),
                _iso(task.next_run_at),
                _iso(task.last_run_at),
                task.last_status.value if task.last_status else None,
                task.last_error,
                task.run_count,
                task.owner,
                task.account_id,
                task.scope_key,
                task.revision,
                task.lease_owner,
                _iso(task.lease_until),
                task.attempt,
                task.max_attempts,
                task.idempotency_key,
                int(task.effect_dispatched),
                _iso(task.cancelled_at),
                task.cancelled_by,
                _iso(task.expires_at),
                task.consent_ref,
                json.dumps(task.metadata),
                task.id,
            ),
        )
        return task

    async def delete(self, task_id: str) -> bool:
        return (
            await self._s.execute_returning_rowcount(
                "DELETE FROM scheduled_tasks WHERE id = ?", (task_id,)
            )
            > 0
        )

    async def claim(
        self,
        task_id: str,
        now: datetime,
        *,
        lease_owner: str = "default",
        lease_seconds: float = 60.0,
        idempotency_key: str | None = None,
    ) -> bool:
        """Compare-and-swap on ``next_run_at`` and lease, with idempotency dedup."""
        lease_until = now + timedelta(seconds=lease_seconds)
        effective_key = idempotency_key or uuid.uuid4().hex
        now_iso = _iso(now)
        lease_iso = _iso(lease_until)
        async with self._s.write_lock:
            if idempotency_key is not None:
                existing_cursor = await self._s.db.execute(
                    "SELECT 1 FROM task_runs WHERE task_id = ? AND idempotency_key = ?",
                    (task_id, idempotency_key),
                )
                try:
                    if await existing_cursor.fetchone() is not None:
                        return False
                finally:
                    await existing_cursor.close()

            cursor = await self._s.db.execute(
                "UPDATE scheduled_tasks SET last_run_at = ?, last_status = ?, next_run_at = NULL, "
                "lease_owner = ?, lease_until = ?, revision = revision + 1, "
                "attempt = attempt + 1, idempotency_key = ?, effect_dispatched = 0 "
                "WHERE id = ? AND enabled = 1 AND cancelled_at IS NULL "
                "AND (last_status IS NULL OR last_status NOT IN (?, ?)) "
                "AND next_run_at IS NOT NULL AND next_run_at <= ? "
                "AND (lease_until IS NULL OR lease_until <= ?)",
                (
                    now_iso,
                    TaskStatus.RUNNING.value,
                    lease_owner,
                    lease_iso,
                    effective_key,
                    task_id,
                    TaskStatus.UNKNOWN_EFFECT.value,
                    TaskStatus.CANCELLED.value,
                    now_iso,
                    now_iso,
                ),
            )
            if cursor.rowcount <= 0:
                return False

            row_cursor = await self._s.db.execute(
                "SELECT attempt FROM scheduled_tasks WHERE id = ?", (task_id,)
            )
            try:
                attempt_row = await row_cursor.fetchone()
                attempt_num = int(attempt_row["attempt"]) if attempt_row else 1
            finally:
                await row_cursor.close()

            await self._s.db.execute(
                "INSERT INTO task_runs (run_id, task_id, idempotency_key, attempt, "
                "lease_owner, state, effect_dispatched, started_at) "
                "VALUES (?, ?, ?, ?, ?, ?, 0, ?)",
                (
                    uuid.uuid4().hex,
                    task_id,
                    effective_key,
                    attempt_num,
                    lease_owner,
                    TaskStatus.RUNNING.value,
                    now_iso,
                ),
            )
            return True

    async def renew_lease(
        self,
        task_id: str,
        *,
        lease_owner: str,
        lease_until: datetime,
        revision: int,
    ) -> bool:
        changed = await self._s.execute_returning_rowcount(
            "UPDATE scheduled_tasks SET lease_until = ?, revision = revision + 1 "
            "WHERE id = ? AND lease_owner = ? AND revision = ? AND last_status = ?",
            (_iso(lease_until), task_id, lease_owner, revision, TaskStatus.RUNNING.value),
        )
        return changed > 0

    async def mark_effect_dispatched(
        self,
        task_id: str,
        *,
        idempotency_key: str | None = None,
        revision: int | None = None,
    ) -> bool:
        async with self._s.write_lock:
            if revision is not None:
                cursor = await self._s.db.execute(
                    "UPDATE scheduled_tasks SET effect_dispatched = 1, revision = revision + 1 "
                    "WHERE id = ? AND revision = ? AND last_status = ?",
                    (task_id, revision, TaskStatus.RUNNING.value),
                )
            else:
                cursor = await self._s.db.execute(
                    "UPDATE scheduled_tasks SET effect_dispatched = 1, revision = revision + 1 "
                    "WHERE id = ? AND last_status = ?",
                    (task_id, TaskStatus.RUNNING.value),
                )
            if cursor.rowcount <= 0:
                return False
            if idempotency_key is not None:
                await self._s.db.execute(
                    "UPDATE task_runs SET effect_dispatched = 1 WHERE task_id = ? AND idempotency_key = ?",
                    (task_id, idempotency_key),
                )
            return True

    async def cancel(
        self,
        task_id: str,
        *,
        cancelled_by: str,
        now: datetime,
        reason: str | None = None,
    ) -> bool:
        changed = await self._s.execute_returning_rowcount(
            "UPDATE scheduled_tasks SET enabled = 0, last_status = ?, "
            "last_error = COALESCE(?, last_error), cancelled_at = ?, cancelled_by = ?, "
            "lease_owner = NULL, lease_until = NULL, next_run_at = NULL, revision = revision + 1 "
            "WHERE id = ? AND (last_status IS NULL OR last_status != ?)",
            (
                TaskStatus.CANCELLED.value,
                reason,
                _iso(now),
                cancelled_by,
                task_id,
                TaskStatus.CANCELLED.value,
            ),
        )
        return changed > 0

    async def recover_stale_leases(
        self, now: datetime, *, account_id: str | None = None
    ) -> list[ScheduledTask]:
        now_iso = _iso(now)
        if account_id is None:
            rows = await self._s.query(
                "SELECT * FROM scheduled_tasks WHERE last_status = ? "
                "AND lease_until IS NOT NULL AND lease_until <= ?",
                (TaskStatus.RUNNING.value, now_iso),
            )
        else:
            rows = await self._s.query(
                "SELECT * FROM scheduled_tasks WHERE last_status = ? AND account_id = ? "
                "AND lease_until IS NOT NULL AND lease_until <= ?",
                (TaskStatus.RUNNING.value, account_id, now_iso),
            )
        recovered: list[ScheduledTask] = []
        for row in rows:
            task = self._row_to_task(row)
            if task.effect_dispatched:
                task.last_status = TaskStatus.UNKNOWN_EFFECT
                task.enabled = False
                task.next_run_at = None
                task.last_error = (
                    "Lease expired after external effect dispatch; manual reconciliation required."
                )
            elif task.attempt >= task.max_attempts:
                task.last_status = TaskStatus.FAILED
                task.enabled = False
                task.next_run_at = None
                task.last_error = "Exceeded max attempts after lease expiry."
            else:
                task.last_status = TaskStatus.PENDING
                task.next_run_at = now
                task.last_error = "Recovered from expired lease before external effect."
            task.lease_owner = None
            task.lease_until = None
            task.revision += 1
            await self.update(task)
            recovered.append(task)
        return recovered

    @staticmethod
    def _to_params(task: ScheduledTask) -> tuple[Any, ...]:
        return (
            task.id,
            task.name,
            task.prompt,
            task.kind.value,
            task.expression,
            task.timezone,
            int(task.enabled),
            _iso(task.next_run_at),
            _iso(task.last_run_at),
            task.last_status.value if task.last_status else None,
            task.last_error,
            task.run_count,
            _iso(task.created_at),
            task.owner,
            task.account_id,
            task.scope_key,
            task.revision,
            task.lease_owner,
            _iso(task.lease_until),
            task.attempt,
            task.max_attempts,
            task.idempotency_key,
            int(task.effect_dispatched),
            _iso(task.cancelled_at),
            task.cancelled_by,
            _iso(task.expires_at),
            task.consent_ref,
            json.dumps(task.metadata),
        )

    @staticmethod
    def _row_to_task(row: aiosqlite.Row) -> ScheduledTask:
        return ScheduledTask(
            id=row["id"],
            name=row["name"],
            prompt=row["prompt"],
            kind=ScheduleKind(row["kind"]),
            expression=row["expression"],
            timezone=row["timezone"],
            enabled=bool(row["enabled"]),
            next_run_at=_parse_dt(row["next_run_at"]),
            last_run_at=_parse_dt(row["last_run_at"]),
            last_status=TaskStatus(row["last_status"]) if row["last_status"] else None,
            last_error=row["last_error"],
            run_count=int(row["run_count"]),
            created_at=_require_dt(row["created_at"]),
            owner=row["owner"],
            account_id=_row_str(row, "account_id"),
            scope_key=row["scope_key"],
            revision=int(row["revision"]),
            lease_owner=row["lease_owner"],
            lease_until=_parse_dt(row["lease_until"]),
            attempt=int(row["attempt"]),
            max_attempts=int(row["max_attempts"]),
            idempotency_key=row["idempotency_key"],
            effect_dispatched=bool(row["effect_dispatched"]),
            cancelled_at=_parse_dt(row["cancelled_at"]),
            cancelled_by=row["cancelled_by"],
            expires_at=_parse_dt(row["expires_at"]),
            consent_ref=row["consent_ref"],
            metadata=_json_loads(row["metadata"]),
        )


# ------------------------------------------------------------------ watches --
class _WatchRepo:
    _COLUMNS = (
        "id, chat_id, account_id, chat_title, instruction, senders, enabled, created_at, expires_at, "
        "max_replies, reply_count, last_reply_at, stopped_because, metadata"
    )

    def __init__(self, store: SQLiteStorage) -> None:
        self._s = store

    async def create(self, watch: ChatWatch) -> ChatWatch:
        # One watch per (account_id, chat_id), so re-watching replaces rather than stacks.
        await self._s.execute(
            "DELETE FROM chat_watches WHERE chat_id = ? AND account_id = ?",
            (watch.chat_id, watch.account_id),
        )
        await self._s.execute(
            # _COLUMNS is a class constant, never user input.
            f"INSERT INTO chat_watches ({self._COLUMNS}) "  # noqa: S608
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            self._to_params(watch),
        )
        return watch

    async def get(self, watch_id: str) -> ChatWatch | None:
        row = await self._s.query_one("SELECT * FROM chat_watches WHERE id = ?", (watch_id,))
        return self._row_to_watch(row) if row else None

    async def for_chat(self, chat_id: int, *, account_id: str | None = None) -> ChatWatch | None:
        """This chat's watch, or the catch-all one (flight mode) if it has none."""
        if account_id is None:
            row = await self._s.query_one(
                "SELECT * FROM chat_watches WHERE chat_id IN (?, 0) AND enabled = 1 "
                "ORDER BY chat_id = 0 LIMIT 1",
                (chat_id,),
            )
        else:
            row = await self._s.query_one(
                "SELECT * FROM chat_watches WHERE account_id = ? "
                "AND chat_id IN (?, 0) AND enabled = 1 ORDER BY chat_id = 0 LIMIT 1",
                (account_id, chat_id),
            )
        return self._row_to_watch(row) if row else None

    async def list_all(
        self, *, enabled_only: bool = False, account_id: str | None = None
    ) -> list[ChatWatch]:
        clauses: list[str] = []
        params: list[Any] = []
        if enabled_only:
            clauses.append("enabled = 1")
        if account_id is not None:
            clauses.append("account_id = ?")
            params.append(account_id)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM chat_watches{where} ORDER BY created_at DESC"  # noqa: S608
        return [self._row_to_watch(r) for r in await self._s.query(sql, tuple(params))]

    async def update(self, watch: ChatWatch) -> ChatWatch:
        await self._s.execute(
            "UPDATE chat_watches SET chat_id=?, account_id=?, chat_title=?, instruction=?, senders=?, "
            "enabled=?, expires_at=?, max_replies=?, reply_count=?, last_reply_at=?, "
            "stopped_because=?, metadata=? WHERE id=?",
            (
                watch.chat_id,
                watch.account_id,
                watch.chat_title,
                watch.instruction,
                json.dumps(watch.senders),
                int(watch.enabled),
                _iso(watch.expires_at),
                watch.max_replies,
                watch.reply_count,
                _iso(watch.last_reply_at),
                watch.stopped_because,
                json.dumps(watch.metadata),
                watch.id,
            ),
        )
        return watch

    async def delete(self, watch_id: str) -> bool:
        return (
            await self._s.execute_returning_rowcount(
                "DELETE FROM chat_watches WHERE id = ?", (watch_id,)
            )
            > 0
        )

    async def disable_all(self, *, reason: str, account_id: str | None = None) -> int:
        """The kill switch. Disables rather than deletes, so what ran is still
        answerable after the fact."""
        if account_id is None:
            return await self._s.execute_returning_rowcount(
                "UPDATE chat_watches SET enabled = 0, stopped_because = ? WHERE enabled = 1",
                (reason,),
            )
        return await self._s.execute_returning_rowcount(
            "UPDATE chat_watches SET enabled = 0, stopped_because = ? "
            "WHERE enabled = 1 AND account_id = ?",
            (reason, account_id),
        )

    @staticmethod
    def _to_params(watch: ChatWatch) -> tuple[Any, ...]:
        return (
            watch.id,
            watch.chat_id,
            watch.account_id,
            watch.chat_title,
            watch.instruction,
            json.dumps(watch.senders),
            int(watch.enabled),
            _iso(watch.created_at),
            _iso(watch.expires_at),
            watch.max_replies,
            watch.reply_count,
            _iso(watch.last_reply_at),
            watch.stopped_because,
            json.dumps(watch.metadata),
        )

    @staticmethod
    def _row_to_watch(row: aiosqlite.Row) -> ChatWatch:
        senders = json.loads(row["senders"] or "[]")
        return ChatWatch(
            id=row["id"],
            chat_id=int(row["chat_id"]),
            account_id=_row_str(row, "account_id"),
            chat_title=row["chat_title"],
            instruction=row["instruction"],
            senders=[int(s) for s in senders if isinstance(s, int | str)],
            enabled=bool(row["enabled"]),
            created_at=_require_dt(row["created_at"]),
            expires_at=_parse_dt(row["expires_at"]),
            max_replies=int(row["max_replies"]),
            reply_count=int(row["reply_count"]),
            last_reply_at=_parse_dt(row["last_reply_at"]),
            stopped_because=row["stopped_because"],
            metadata=_json_loads(row["metadata"]),
        )


# --------------------------------------------------------------------- audit --
class _AuditRepo:
    def __init__(self, store: SQLiteStorage) -> None:
        self._s = store

    async def record(self, entry: AuditEntry) -> None:
        await self._s.execute(
            "INSERT INTO audit_log (id, run_id, conversation_id, account_id, timestamp, method, risk, "
            "decision, target, argument_digest, argument_preview, succeeded, error, "
            "duration_ms, suspicion, origin) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                entry.id,
                entry.run_id,
                entry.conversation_id,
                entry.account_id,
                _iso(entry.timestamp),
                entry.method,
                entry.risk,
                entry.decision,
                entry.target,
                entry.argument_digest,
                entry.argument_preview,
                int(entry.succeeded),
                entry.error,
                entry.duration_ms,
                entry.suspicion,
                entry.origin,
            ),
        )

    async def list_recent(
        self,
        *,
        run_id: str | None = None,
        account_id: str | None = None,
        limit: int = 100,
    ) -> list[AuditEntry]:
        clauses: list[str] = []
        params: list[Any] = []
        if run_id:
            clauses.append("run_id = ?")
            params.append(run_id)
        if account_id is not None:
            clauses.append("account_id = ?")
            params.append(account_id)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        sql = f"SELECT * FROM audit_log{where} ORDER BY timestamp DESC LIMIT ?"  # noqa: S608
        rows = await self._s.query(sql, tuple(params))
        return [self._row_to_entry(r) for r in rows]

    async def prune(self, older_than: datetime) -> int:
        return await self._s.execute_returning_rowcount(
            "DELETE FROM audit_log WHERE timestamp < ?", (_iso(older_than),)
        )

    @staticmethod
    def _row_to_entry(row: aiosqlite.Row) -> AuditEntry:
        return AuditEntry(
            id=row["id"],
            run_id=row["run_id"],
            conversation_id=row["conversation_id"],
            account_id=_row_str(row, "account_id"),
            timestamp=_require_dt(row["timestamp"]),
            method=row["method"],
            risk=row["risk"],
            decision=row["decision"],
            target=row["target"],
            argument_digest=row["argument_digest"],
            argument_preview=row["argument_preview"],
            succeeded=bool(row["succeeded"]),
            error=row["error"],
            duration_ms=float(row["duration_ms"]),
            suspicion=float(row["suspicion"] or 0.0),
            origin=row["origin"],
        )


class _PersonaRepo:
    """SQLite implementation of :class:`~tgagent.storage.base.PersonaRepository`."""

    def __init__(self, storage: SQLiteStorage) -> None:
        self._s = storage

    async def save_profile(self, profile: PersonaProfile) -> PersonaProfile:
        await self._s.execute(
            """
            INSERT INTO personas (
                persona_id, version, name, role_description, style_rules, tone,
                conversation_language, status, created_by, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(persona_id, version) DO UPDATE SET
                name = excluded.name,
                role_description = excluded.role_description,
                style_rules = excluded.style_rules,
                tone = excluded.tone,
                conversation_language = excluded.conversation_language,
                status = excluded.status,
                updated_at = excluded.updated_at
            """,
            (
                profile.persona_id,
                profile.version,
                profile.name,
                profile.role_description,
                profile.style_rules,
                profile.tone,
                profile.conversation_language,
                profile.status.value,
                profile.created_by,
                _iso(profile.created_at),
                _iso(profile.updated_at),
            ),
        )
        return profile

    async def get_profile(self, persona_id: str, *, version: int) -> PersonaProfile | None:
        row = await self._s.query_one(
            "SELECT * FROM personas WHERE persona_id = ? AND version = ?",
            (persona_id, version),
        )
        return self._row_to_profile(row) if row else None

    async def get_latest_profile(
        self, persona_id: str, *, active_only: bool = False
    ) -> PersonaProfile | None:
        if active_only:
            row = await self._s.query_one(
                """
                SELECT * FROM personas
                WHERE persona_id = ? AND status = ?
                ORDER BY version DESC LIMIT 1
                """,
                (persona_id, PersonaStatus.ACTIVE.value),
            )
        else:
            row = await self._s.query_one(
                "SELECT * FROM personas WHERE persona_id = ? ORDER BY version DESC LIMIT 1",
                (persona_id,),
            )
        return self._row_to_profile(row) if row else None

    async def list_profiles(self) -> list[PersonaProfile]:
        rows = await self._s.query("SELECT * FROM personas ORDER BY persona_id ASC, version DESC")
        return [self._row_to_profile(r) for r in rows]

    async def assign(self, assignment: PersonaAssignment) -> PersonaAssignment:
        await self._s.execute(
            """
            INSERT INTO persona_assignments (
                scope_key, persona_id, persona_version, override_style,
                override_language, assigned_by, assigned_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(scope_key) DO UPDATE SET
                persona_id = excluded.persona_id,
                persona_version = excluded.persona_version,
                override_style = excluded.override_style,
                override_language = excluded.override_language,
                assigned_by = excluded.assigned_by,
                assigned_at = excluded.assigned_at
            """,
            (
                assignment.scope_key,
                assignment.persona_id,
                assignment.persona_version,
                assignment.override_style,
                assignment.override_language,
                assignment.assigned_by,
                _iso(assignment.assigned_at),
            ),
        )
        return assignment

    async def get_assignment(self, scope_key: str) -> PersonaAssignment | None:
        row = await self._s.query_one(
            "SELECT * FROM persona_assignments WHERE scope_key = ?",
            (scope_key,),
        )
        return self._row_to_assignment(row) if row else None

    async def remove_assignment(self, scope_key: str) -> bool:
        count = await self._s.execute_returning_rowcount(
            "DELETE FROM persona_assignments WHERE scope_key = ?",
            (scope_key,),
        )
        return count > 0

    async def add_example(self, example: PersonaExample) -> PersonaExample:
        await self._s.execute(
            """
            INSERT INTO persona_examples (
                example_id, persona_id, scope_key, user_input, assistant_reply,
                source, consent_ref, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(example_id) DO UPDATE SET
                user_input = excluded.user_input,
                assistant_reply = excluded.assistant_reply,
                source = excluded.source,
                consent_ref = excluded.consent_ref
            """,
            (
                example.example_id,
                example.persona_id,
                example.scope_key,
                example.user_input,
                example.assistant_reply,
                example.source.value,
                example.consent_ref,
                _iso(example.created_at),
            ),
        )
        return example

    async def list_examples(
        self, persona_id: str, *, scope_key: str, limit: int = 20
    ) -> list[PersonaExample]:
        rows = await self._s.query(
            """
            SELECT * FROM persona_examples
            WHERE persona_id = ? AND scope_key = ?
            ORDER BY created_at ASC LIMIT ?
            """,
            (persona_id, scope_key, limit),
        )
        return [self._row_to_example(r) for r in rows]

    async def remove_example(self, example_id: str) -> bool:
        count = await self._s.execute_returning_rowcount(
            "DELETE FROM persona_examples WHERE example_id = ?",
            (example_id,),
        )
        return count > 0

    @staticmethod
    def _row_to_profile(row: aiosqlite.Row) -> PersonaProfile:
        return PersonaProfile(
            persona_id=row["persona_id"],
            version=int(row["version"]),
            name=row["name"],
            role_description=row["role_description"],
            style_rules=row["style_rules"],
            tone=row["tone"],
            conversation_language=row["conversation_language"],
            status=PersonaStatus(row["status"]),
            created_by=row["created_by"],
            created_at=_require_dt(row["created_at"]),
            updated_at=_require_dt(row["updated_at"]),
        )

    @staticmethod
    def _row_to_assignment(row: aiosqlite.Row) -> PersonaAssignment:
        return PersonaAssignment(
            scope_key=row["scope_key"],
            persona_id=row["persona_id"],
            persona_version=int(row["persona_version"])
            if row["persona_version"] is not None
            else None,
            override_style=row["override_style"],
            override_language=row["override_language"],
            assigned_by=row["assigned_by"],
            assigned_at=_require_dt(row["assigned_at"]),
        )

    @staticmethod
    def _row_to_example(row: aiosqlite.Row) -> PersonaExample:
        return PersonaExample(
            example_id=row["example_id"],
            persona_id=row["persona_id"],
            scope_key=row["scope_key"],
            user_input=row["user_input"],
            assistant_reply=row["assistant_reply"],
            source=ExampleSource(row["source"]),
            consent_ref=row["consent_ref"],
            created_at=_require_dt(row["created_at"]),
        )


class _SubscriptionRepo:
    def __init__(self, store: SQLiteStorage) -> None:
        self._s = store

    async def create(self, subscription: EventSubscription) -> EventSubscription:
        await self._s.execute(
            "INSERT INTO event_subscriptions ("
            "id, scope_key, account_id, chat_id, owner, event_type, filter_terms_json, "
            "filter_enabled, enabled, cursor_message_id, last_event_at, expires_at, "
            "quota_limit, quota_used, paused, pause_reason, digest_mode, draft_allowed, "
            "consent_ref, created_at, updated_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                subscription.id,
                subscription.scope_key,
                subscription.account_id,
                subscription.chat_id,
                subscription.owner,
                subscription.event_type,
                json.dumps(subscription.filter_terms, ensure_ascii=False),
                int(subscription.filter_enabled),
                int(subscription.enabled),
                subscription.cursor_message_id,
                _iso(subscription.last_event_at),
                _iso(subscription.expires_at),
                subscription.quota_limit,
                subscription.quota_used,
                int(subscription.paused),
                subscription.pause_reason,
                int(subscription.digest_mode),
                int(subscription.draft_allowed),
                subscription.consent_ref,
                _iso(subscription.created_at),
                _iso(subscription.updated_at),
            ),
        )
        return subscription

    async def get(self, subscription_id: str) -> EventSubscription | None:
        row = await self._s.query_one(
            "SELECT * FROM event_subscriptions WHERE id = ?",
            (subscription_id,),
        )
        return self._row_to_subscription(row) if row else None

    async def for_chat(
        self,
        chat_id: int,
        *,
        account_id: str = "default",
        event_type: str = "channel_post",
    ) -> EventSubscription | None:
        row = await self._s.query_one(
            "SELECT * FROM event_subscriptions "
            "WHERE account_id = ? AND chat_id = ? AND event_type = ? "
            "ORDER BY created_at DESC LIMIT 1",
            (account_id, chat_id, event_type),
        )
        return self._row_to_subscription(row) if row else None

    async def list_all(
        self, *, enabled_only: bool = False, account_id: str | None = None
    ) -> list[EventSubscription]:
        clauses: list[str] = []
        params: list[Any] = []
        if enabled_only:
            clauses.append("enabled = 1")
        if account_id is not None:
            clauses.append("account_id = ?")
            params.append(account_id)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM event_subscriptions{where} ORDER BY created_at DESC"  # noqa: S608
        return [self._row_to_subscription(r) for r in await self._s.query(sql, tuple(params))]

    async def update(self, subscription: EventSubscription) -> EventSubscription:
        await self._s.execute(
            "UPDATE event_subscriptions SET scope_key=?, account_id=?, chat_id=?, owner=?, "
            "event_type=?, filter_terms_json=?, filter_enabled=?, enabled=?, "
            "cursor_message_id=?, last_event_at=?, expires_at=?, quota_limit=?, quota_used=?, "
            "paused=?, pause_reason=?, digest_mode=?, draft_allowed=?, consent_ref=?, "
            "updated_at=? WHERE id=?",
            (
                subscription.scope_key,
                subscription.account_id,
                subscription.chat_id,
                subscription.owner,
                subscription.event_type,
                json.dumps(subscription.filter_terms, ensure_ascii=False),
                int(subscription.filter_enabled),
                int(subscription.enabled),
                subscription.cursor_message_id,
                _iso(subscription.last_event_at),
                _iso(subscription.expires_at),
                subscription.quota_limit,
                subscription.quota_used,
                int(subscription.paused),
                subscription.pause_reason,
                int(subscription.digest_mode),
                int(subscription.draft_allowed),
                subscription.consent_ref,
                _iso(subscription.updated_at),
                subscription.id,
            ),
        )
        return subscription

    async def claim_event(self, event: SubscriptionEventRecord) -> SubscriptionEventRecord | None:
        rowcount = await self._s.execute_returning_rowcount(
            "INSERT OR IGNORE INTO subscription_events ("
            "id, subscription_id, scope_key, event_key, message_id, matched_term, "
            "state, summary_text, draft_text, created_at, updated_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                event.id,
                event.subscription_id,
                event.scope_key,
                event.event_key,
                event.message_id,
                event.matched_term,
                event.state.value,
                event.summary_text,
                event.draft_text,
                _iso(event.created_at),
                _iso(event.updated_at),
            ),
        )
        if rowcount == 0:
            return None
        return event

    async def update_event(self, event: SubscriptionEventRecord) -> SubscriptionEventRecord:
        await self._s.execute(
            "UPDATE subscription_events SET matched_term=?, state=?, summary_text=?, "
            "draft_text=?, updated_at=? WHERE id=?",
            (
                event.matched_term,
                event.state.value,
                event.summary_text,
                event.draft_text,
                _iso(event.updated_at),
                event.id,
            ),
        )
        return event

    async def list_events(
        self, subscription_id: str, *, limit: int = 100
    ) -> list[SubscriptionEventRecord]:
        rows = await self._s.query(
            "SELECT * FROM subscription_events WHERE subscription_id = ? "
            "ORDER BY message_id ASC LIMIT ?",
            (subscription_id, limit),
        )
        return [self._row_to_event(r) for r in rows]

    @staticmethod
    def _row_to_subscription(row: aiosqlite.Row) -> EventSubscription:
        raw_terms = row["filter_terms_json"]
        terms = json.loads(raw_terms) if raw_terms else []
        return EventSubscription(
            id=row["id"],
            scope_key=row["scope_key"],
            account_id=row["account_id"],
            chat_id=int(row["chat_id"]),
            owner=row["owner"],
            event_type=row["event_type"],
            filter_terms=[str(t) for t in terms] if isinstance(terms, list) else [],
            filter_enabled=bool(row["filter_enabled"]),
            enabled=bool(row["enabled"]),
            cursor_message_id=int(row["cursor_message_id"]),
            last_event_at=_parse_dt(row["last_event_at"]),
            expires_at=_parse_dt(row["expires_at"]),
            quota_limit=int(row["quota_limit"]),
            quota_used=int(row["quota_used"]),
            paused=bool(row["paused"]),
            pause_reason=row["pause_reason"],
            digest_mode=bool(row["digest_mode"]),
            draft_allowed=bool(row["draft_allowed"]),
            consent_ref=row["consent_ref"],
            created_at=_require_dt(row["created_at"]),
            updated_at=_require_dt(row["updated_at"]),
        )

    @staticmethod
    def _row_to_event(row: aiosqlite.Row) -> SubscriptionEventRecord:
        return SubscriptionEventRecord(
            id=row["id"],
            subscription_id=row["subscription_id"],
            scope_key=row["scope_key"],
            event_key=row["event_key"],
            message_id=int(row["message_id"]),
            matched_term=row["matched_term"],
            state=SubscriptionEventState(row["state"]),
            summary_text=row["summary_text"],
            draft_text=row["draft_text"],
            created_at=_require_dt(row["created_at"]),
            updated_at=_require_dt(row["updated_at"]),
        )


class _NotificationRepo:
    def __init__(self, store: SQLiteStorage) -> None:
        self._s = store

    async def enqueue(self, notification: OwnerNotification) -> OwnerNotification:
        rowcount = await self._s.execute_returning_rowcount(
            "INSERT OR IGNORE INTO owner_notifications ("
            "id, subscription_id, scope_key, recipient_id, dedup_key, event_type, "
            "title_ru, body_ru, state, attempts, max_attempts, effect_dispatched, "
            "expires_at, next_attempt_at, last_error, created_at, updated_at, sent_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                notification.id,
                notification.subscription_id,
                notification.scope_key,
                notification.recipient_id,
                notification.dedup_key,
                notification.event_type,
                notification.title_ru,
                notification.body_ru,
                notification.state.value,
                notification.attempts,
                notification.max_attempts,
                int(notification.effect_dispatched),
                _iso(notification.expires_at),
                _iso(notification.next_attempt_at),
                notification.last_error,
                _iso(notification.created_at),
                _iso(notification.updated_at),
                _iso(notification.sent_at),
            ),
        )
        if rowcount == 0:
            existing = await self.get_by_dedup_key(notification.dedup_key)
            if existing is not None:
                return existing
        return notification

    async def get(self, notification_id: str) -> OwnerNotification | None:
        row = await self._s.query_one(
            "SELECT * FROM owner_notifications WHERE id = ?",
            (notification_id,),
        )
        return self._row_to_notification(row) if row else None

    async def get_by_dedup_key(self, dedup_key: str) -> OwnerNotification | None:
        row = await self._s.query_one(
            "SELECT * FROM owner_notifications WHERE dedup_key = ?",
            (dedup_key,),
        )
        return self._row_to_notification(row) if row else None

    async def list_due(self, *, now: datetime, limit: int = 50) -> list[OwnerNotification]:
        now_iso = _iso(now)
        rows = await self._s.query(
            "SELECT * FROM owner_notifications "
            "WHERE state = 'pending' AND (next_attempt_at IS NULL OR next_attempt_at <= ?) "
            "ORDER BY created_at ASC LIMIT ?",
            (now_iso, limit),
        )
        return [self._row_to_notification(r) for r in rows]

    async def list_by_state(
        self, state: NotificationState, *, limit: int = 100
    ) -> list[OwnerNotification]:
        rows = await self._s.query(
            "SELECT * FROM owner_notifications WHERE state = ? ORDER BY created_at ASC LIMIT ?",
            (state.value, limit),
        )
        return [self._row_to_notification(r) for r in rows]

    async def update(self, notification: OwnerNotification) -> OwnerNotification:
        await self._s.execute(
            "UPDATE owner_notifications SET state=?, attempts=?, effect_dispatched=?, "
            "next_attempt_at=?, last_error=?, updated_at=?, sent_at=? WHERE id=?",
            (
                notification.state.value,
                notification.attempts,
                int(notification.effect_dispatched),
                _iso(notification.next_attempt_at),
                notification.last_error,
                _iso(notification.updated_at),
                _iso(notification.sent_at),
                notification.id,
            ),
        )
        return notification

    async def cancel_for_subscription(
        self, subscription_id: str, *, reason: str, now: datetime
    ) -> int:
        return await self._s.execute_returning_rowcount(
            "UPDATE owner_notifications SET state=?, last_error=?, updated_at=? "
            "WHERE subscription_id = ? AND state = ?",
            (
                NotificationState.CANCELLED.value,
                reason,
                _iso(now),
                subscription_id,
                NotificationState.PENDING.value,
            ),
        )

    @staticmethod
    def _row_to_notification(row: aiosqlite.Row) -> OwnerNotification:
        return OwnerNotification(
            id=row["id"],
            subscription_id=row["subscription_id"],
            scope_key=row["scope_key"],
            recipient_id=int(row["recipient_id"]),
            dedup_key=row["dedup_key"],
            event_type=row["event_type"],
            title_ru=row["title_ru"],
            body_ru=row["body_ru"],
            state=NotificationState(row["state"]),
            attempts=int(row["attempts"]),
            max_attempts=int(row["max_attempts"]),
            effect_dispatched=bool(row["effect_dispatched"]),
            expires_at=_parse_dt(row["expires_at"]),
            next_attempt_at=_parse_dt(row["next_attempt_at"]),
            last_error=row["last_error"],
            created_at=_require_dt(row["created_at"]),
            updated_at=_require_dt(row["updated_at"]),
            sent_at=_parse_dt(row["sent_at"]),
        )
