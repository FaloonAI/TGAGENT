"""Optional PostgreSQL storage implementation behind the narrow Storage protocols (ADR-0008).

Nothing outside this module and the composition root imports PostgreSQL drivers directly.
When connecting via a DSN without an injected ``pool``, ``psycopg`` is imported lazily so
default SQLite installations remain dependency-free.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import math
import re
import sys
import uuid
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol, Self, runtime_checkable

from tgagent.errors import ConfigError, MigrationError, StorageError
from tgagent.observability.logging import get_logger
from tgagent.persona.models import (
    ExampleSource,
    PersonaAssignment,
    PersonaExample,
    PersonaProfile,
    PersonaStatus,
)
from tgagent.security.consent import ConsentStore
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
from tgagent.storage.postgres_migrations import (
    POSTGRES_SCHEMA_VERSION,
    render_postgres_migrations,
)

log = get_logger(__name__)

_PLACEHOLDER_RE = re.compile(r"\$(\d+)")


@runtime_checkable
class PgCursor(Protocol):
    """Minimal async cursor protocol returned by a PostgreSQL connection."""

    rowcount: int

    async def fetchall(self) -> list[Mapping[str, Any]]: ...

    async def fetchone(self) -> Mapping[str, Any] | None: ...


@runtime_checkable
class PgConnection(Protocol):
    """Minimal async connection protocol for executing parameterized ``$1..$N`` SQL."""

    async def execute(self, sql: str, params: tuple[Any, ...] = ()) -> PgCursor: ...


@runtime_checkable
class PgPool(Protocol):
    """Connection and transaction provider for :class:`PostgresStorage`."""

    def connection(self) -> AbstractAsyncContextManager[PgConnection]: ...

    def transaction(self) -> AbstractAsyncContextManager[PgConnection]: ...

    async def close(self) -> None: ...


def _to_psycopg_sql(sql: str, params: tuple[Any, ...]) -> tuple[str, tuple[Any, ...]]:
    """Convert ordered ``$1..$N`` placeholders into ``psycopg`` ``%s`` placeholders."""
    if not params:
        return sql, params
    ordered: list[Any] = []

    def _replace(match: re.Match[str]) -> str:
        idx = int(match.group(1)) - 1
        if idx < 0 or idx >= len(params):
            raise StorageError(f"SQL placeholder ${idx + 1} out of range for {len(params)} params.")
        ordered.append(params[idx])
        return "%s"

    converted = _PLACEHOLDER_RE.sub(_replace, sql)
    return converted, tuple(ordered)


class _PsycopgCursorWrapper:
    def __init__(self, rows: list[dict[str, Any]], rowcount: int) -> None:
        self._rows = rows
        self.rowcount = rowcount

    async def fetchall(self) -> list[Mapping[str, Any]]:
        return list(self._rows)

    async def fetchone(self) -> Mapping[str, Any] | None:
        return self._rows[0] if self._rows else None


class _PsycopgConnectionWrapper:
    def __init__(self, conn: Any) -> None:
        self._conn = conn

    async def execute(self, sql: str, params: tuple[Any, ...] = ()) -> _PsycopgCursorWrapper:
        converted, ordered = _to_psycopg_sql(sql, params)
        async with self._conn.cursor() as cur:
            await cur.execute(converted, ordered if ordered else None)
            rc = int(cur.rowcount or 0)
            if cur.description is None:
                return _PsycopgCursorWrapper([], rc)
            cols = [desc.name for desc in cur.description]
            raw_rows = await cur.fetchall()
            rows = [dict(zip(cols, row, strict=True)) for row in raw_rows]
            return _PsycopgCursorWrapper(rows, rc)


class PsycopgPoolAdapter:
    """Lazy ``psycopg`` 3 async connection pool implementing :class:`PgPool`."""

    def __init__(
        self,
        dsn: str,
        *,
        schema: str = "public",
        min_pool_size: int = 1,
        max_pool_size: int = 5,
        connect_timeout_seconds: float = 10.0,
    ) -> None:
        self._dsn = dsn
        self._schema = schema
        self._min_pool_size = min_pool_size
        self._max_pool_size = max_pool_size
        self._connect_timeout = connect_timeout_seconds
        self._lock = asyncio.Lock()
        self._conns: list[Any] = []
        self._available: asyncio.Queue[Any] = asyncio.Queue()

    async def _open_conn(self) -> Any:
        try:
            import psycopg  # type: ignore[import-not-found]
        except ImportError as exc:
            raise ConfigError(
                "PostgreSQL backend requires the optional `postgres` extra. "
                'Install it with `pip install "tgagent[postgres]"`.'
            ) from exc

        if sys.platform == "win32" and isinstance(
            asyncio.get_running_loop(), asyncio.ProactorEventLoop
        ):
            raise ConfigError(
                "Psycopg async requires SelectorEventLoop on Windows. "
                "Use asyncio.SelectorEventLoop(selectors.SelectSelector())."
            )

        conn = await psycopg.AsyncConnection.connect(
            self._dsn,
            autocommit=True,
            connect_timeout=max(1, int(self._connect_timeout)),
        )
        if self._schema != "public":
            async with conn.cursor() as cur:
                await cur.execute(f"CREATE SCHEMA IF NOT EXISTS {self._schema}")
                await cur.execute(f"SET search_path TO {self._schema}, public")
        return conn

    async def _acquire(self) -> Any:
        try:
            return self._available.get_nowait()
        except asyncio.QueueEmpty:
            async with self._lock:
                if len(self._conns) < self._max_pool_size:
                    conn = await self._open_conn()
                    self._conns.append(conn)
                    return conn
            return await self._available.get()

    def _release(self, conn: Any) -> None:
        self._available.put_nowait(conn)

    @asynccontextmanager
    async def connection(self) -> AsyncIterator[PgConnection]:
        conn = await self._acquire()
        try:
            yield _PsycopgConnectionWrapper(conn)
        finally:
            self._release(conn)

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[PgConnection]:
        conn = await self._acquire()
        try:
            async with conn.transaction():
                yield _PsycopgConnectionWrapper(conn)
        finally:
            self._release(conn)

    async def close(self) -> None:
        while not self._available.empty():
            with contextlib.suppress(asyncio.QueueEmpty):
                self._available.get_nowait()
        for conn in self._conns:
            with contextlib.suppress(Exception):
                await conn.close()
        self._conns.clear()


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat()


def _parse_dt(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    parsed = datetime.fromisoformat(str(value))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _require_dt(value: Any) -> datetime:
    parsed = _parse_dt(value)
    if parsed is None:
        raise StorageError("Expected a timestamp column to be non-null.")
    return parsed


def _json_dict(value: Any) -> dict[str, Any]:
    if value is None or value == "":
        return {}
    if isinstance(value, dict):
        return dict(value)
    try:
        loaded = json.loads(str(value))
    except json.JSONDecodeError as exc:
        raise StorageError(f"Corrupt JSON column: {exc}") from exc
    return loaded if isinstance(loaded, dict) else {}


def _json_list(value: Any) -> list[Any]:
    if value is None or value == "":
        return []
    if isinstance(value, list):
        return list(value)
    try:
        loaded = json.loads(str(value))
    except json.JSONDecodeError as exc:
        raise StorageError(f"Corrupt JSON array column: {exc}") from exc
    return loaded if isinstance(loaded, list) else []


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
    allowed, _ = record.permits(
        actor_id=scope.participant_id,
        chat_id=scope.chat_id,
        purpose="memory",
        profile_id=scope.profile_id,
        account_id=scope.account_id,
        now=current,
    )
    return allowed


def _cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    if not a or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


class PostgresStorage:
    """Async PostgreSQL backend implementing :class:`~tgagent.storage.base.Storage`."""

    def __init__(
        self,
        dsn: str | None = None,
        *,
        pool: PgPool | None = None,
        schema: str = "public",
        min_pool_size: int = 1,
        max_pool_size: int = 5,
        connect_timeout_seconds: float = 10.0,
        pgvector_enabled: bool = False,
        pgvector_dimensions: int = 384,
    ) -> None:
        if pool is None and (dsn is None or not dsn.strip()):
            raise ConfigError(
                "PostgresStorage requires either a non-empty DSN or an injected pool."
            )
        self._dsn = dsn
        self._pool: PgPool | None = pool
        self._schema = schema
        self._min_pool_size = min_pool_size
        self._max_pool_size = max_pool_size
        self._connect_timeout = connect_timeout_seconds
        self.pgvector_enabled = pgvector_enabled
        self.pgvector_dimensions = pgvector_dimensions
        self._connected = False

        self.conversations = _PgConversationRepo(self)
        self.memory = _PgMemoryRepo(self)
        self.tasks = _PgTaskRepo(self)
        self.watches = _PgWatchRepo(self)
        self.audit = _PgAuditRepo(self)
        self.personas = _PgPersonaRepo(self)
        self.subscriptions = _PgSubscriptionRepo(self)
        self.notifications = _PgNotificationRepo(self)

    def render_schema_ddl(self) -> list[str]:
        """Return ordered DDL statements for inspection and testing."""
        statements: list[str] = []
        for _, _, stmts in render_postgres_migrations(
            schema=self._schema,
            pgvector_enabled=self.pgvector_enabled,
            pgvector_dimensions=self.pgvector_dimensions,
        ):
            statements.extend(stmts)
        return statements

    @property
    def pool(self) -> PgPool:
        if self._pool is None:
            raise StorageError("PostgresStorage pool is not initialized.")
        return self._pool

    async def connect(self) -> None:
        if self._connected:
            return
        if self._pool is None:
            assert self._dsn is not None
            self._pool = PsycopgPoolAdapter(
                self._dsn,
                schema=self._schema,
                min_pool_size=self._min_pool_size,
                max_pool_size=self._max_pool_size,
                connect_timeout_seconds=self._connect_timeout,
            )
        await self._apply_migrations()
        self._connected = True
        log.info(
            "storage.postgres_connected",
            schema=self._schema,
            pgvector=self.pgvector_enabled,
            schema_version=POSTGRES_SCHEMA_VERSION,
        )

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.close()
        self._connected = False

    async def __aenter__(self) -> Self:
        await self.connect()
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.close()

    async def _apply_migrations(self) -> None:
        async with self.pool.transaction() as conn:
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version     INTEGER PRIMARY KEY,
                    description TEXT NOT NULL,
                    applied_at  TIMESTAMPTZ NOT NULL
                )
                """
            )
            cur = await conn.execute(
                "SELECT COALESCE(MAX(version), 0) AS ver FROM schema_migrations"
            )
            row = await cur.fetchone()
            current_version = int(row["ver"]) if row and row["ver"] is not None else 0

        if current_version > POSTGRES_SCHEMA_VERSION:
            raise MigrationError(
                f"PostgreSQL schema version {current_version} is newer than supported {POSTGRES_SCHEMA_VERSION}."
            )

        for version, description, statements in render_postgres_migrations(
            schema=self._schema,
            pgvector_enabled=self.pgvector_enabled,
            pgvector_dimensions=self.pgvector_dimensions,
        ):
            if version <= current_version:
                continue
            try:
                async with self.pool.transaction() as conn:
                    for stmt in statements:
                        await conn.execute(stmt)
                    await conn.execute(
                        "INSERT INTO schema_migrations (version, description, applied_at) "
                        "VALUES ($1, $2, $3)",
                        (version, description, _iso(datetime.now(UTC))),
                    )
            except Exception as exc:
                raise MigrationError(
                    f"PostgreSQL migration {version} ({description}) failed: {exc}"
                ) from exc

    async def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        async with self.pool.connection() as conn:
            await conn.execute(sql, params)

    async def execute_returning_rowcount(self, sql: str, params: tuple[Any, ...] = ()) -> int:
        async with self.pool.connection() as conn:
            cur = await conn.execute(sql, params)
            return int(cur.rowcount or 0)

    async def query(self, sql: str, params: tuple[Any, ...] = ()) -> list[Mapping[str, Any]]:
        async with self.pool.connection() as conn:
            cur = await conn.execute(sql, params)
            return await cur.fetchall()

    async def query_one(self, sql: str, params: tuple[Any, ...] = ()) -> Mapping[str, Any] | None:
        async with self.pool.connection() as conn:
            cur = await conn.execute(sql, params)
            return await cur.fetchone()

    async def purge_chat(self, chat_id: int | str) -> dict[str, int]:
        """Delete or disable persisted state scoped to *chat_id*."""
        chat_int = int(chat_id)
        watches_deleted = await self.execute_returning_rowcount(
            "DELETE FROM chat_watches WHERE chat_id = $1", (chat_int,)
        )
        memory_deleted = await self.execute_returning_rowcount(
            "DELETE FROM memory_facts WHERE chat_id = $1 OR source = $2 "
            "OR source LIKE $3 OR key LIKE $4",
            (str(chat_int), str(chat_int), f"%chat/{chat_int}%", f"chat:{chat_int}:%"),
        )
        memory_deleted += await self.execute_returning_rowcount(
            "DELETE FROM memory_context_entries WHERE chat_id = $1",
            (str(chat_int),),
        )
        memory_deleted += await self.execute_returning_rowcount(
            "DELETE FROM memory_summaries WHERE chat_id = $1",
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

            def _prune_media() -> int:
                if not media_dir.exists():
                    return 0
                count = 0
                for item in media_dir.rglob("*"):
                    if item.is_file():
                        with contextlib.suppress(OSError):
                            if item.stat().st_mtime <= cutoff_epoch:
                                item.unlink()
                                count += 1
                return count

            media_pruned = await asyncio.to_thread(_prune_media)

        return {"audit_pruned": audit_pruned, "media_pruned": media_pruned}


class _PgConversationRepo:
    def __init__(self, store: PostgresStorage) -> None:
        self._s = store

    async def create_conversation(self, conversation: Conversation) -> Conversation:
        await self._s.execute(
            "INSERT INTO conversations (id, title, account_id, created_at, updated_at, metadata) "
            "VALUES ($1, $2, $3, $4, $5, $6)",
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
            "SELECT * FROM conversations WHERE id = $1", (conversation_id,)
        )
        return self._row_to_conversation(row) if row else None

    async def list_conversations(
        self, *, limit: int = 20, offset: int = 0, account_id: str | None = None
    ) -> list[Conversation]:
        if account_id is None:
            rows = await self._s.query(
                "SELECT * FROM conversations ORDER BY updated_at DESC LIMIT $1 OFFSET $2",
                (limit, offset),
            )
        else:
            rows = await self._s.query(
                "SELECT * FROM conversations WHERE account_id = $1 "
                "ORDER BY updated_at DESC LIMIT $2 OFFSET $3",
                (account_id, limit, offset),
            )
        return [self._row_to_conversation(r) for r in rows]

    async def touch_conversation(self, conversation_id: str, *, title: str | None = None) -> None:
        if title is None:
            await self._s.execute(
                "UPDATE conversations SET updated_at = $1 WHERE id = $2",
                (_iso(datetime.now(UTC)), conversation_id),
            )
        else:
            await self._s.execute(
                "UPDATE conversations SET updated_at = $1, title = $2 WHERE id = $3",
                (_iso(datetime.now(UTC)), title, conversation_id),
            )

    async def delete_conversation(self, conversation_id: str) -> bool:
        return (
            await self._s.execute_returning_rowcount(
                "DELETE FROM conversations WHERE id = $1", (conversation_id,)
            )
            > 0
        )

    async def add_message(self, message: StoredMessage) -> StoredMessage:
        await self._s.execute(
            "INSERT INTO messages (id, conversation_id, role, content, created_at, token_estimate) "
            "VALUES ($1, $2, $3, $4, $5, $6)",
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
        if limit is None:
            rows = await self._s.query(
                "SELECT * FROM messages WHERE conversation_id = $1 ORDER BY created_at ASC, id ASC",
                (conversation_id,),
            )
        else:
            rows = await self._s.query(
                "SELECT * FROM (SELECT * FROM messages WHERE conversation_id = $1 "
                "ORDER BY created_at DESC, id DESC LIMIT $2) sub "
                "ORDER BY created_at ASC, id ASC",
                (conversation_id, limit),
            )
        return [self._row_to_message(r) for r in rows]

    @staticmethod
    def _row_to_conversation(row: Mapping[str, Any]) -> Conversation:
        return Conversation(
            id=str(row["id"]),
            title=str(row["title"]),
            account_id=str(row.get("account_id") or "default"),
            created_at=_require_dt(row["created_at"]),
            updated_at=_require_dt(row["updated_at"]),
            metadata=_json_dict(row["metadata"]),
        )

    @staticmethod
    def _row_to_message(row: Mapping[str, Any]) -> StoredMessage:
        return StoredMessage(
            id=str(row["id"]),
            conversation_id=str(row["conversation_id"]),
            role=MessageRole(str(row["role"])),
            content=_json_dict(row["content"]),
            created_at=_require_dt(row["created_at"]),
            token_estimate=int(row["token_estimate"]),
        )


class _PgMemoryRepo:
    def __init__(self, store: PostgresStorage) -> None:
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
            ") VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17, $18) "
            "ON CONFLICT(scope_key, key) DO UPDATE SET "
            "value = EXCLUDED.value, category = EXCLUDED.category, source = EXCLUDED.source, "
            "updated_at = EXCLUDED.updated_at, kind = EXCLUDED.kind, "
            "provenance_ref = EXCLUDED.provenance_ref, consent_ref = EXCLUDED.consent_ref, "
            "expires_at = EXCLUDED.expires_at, quarantined = EXCLUDED.quarantined, "
            "embedding_version = EXCLUDED.embedding_version",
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
                bool(fact.quarantined),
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
            "SELECT * FROM memory_facts WHERE scope_key = $1 AND key = $2 AND quarantined = $3",
            (eff.scope_key, key, False),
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
            "WHERE scope_key = $1 AND quarantined = $2 AND (key LIKE $3 OR value LIKE $4) "
            "ORDER BY updated_at DESC LIMIT $5",
            (eff.scope_key, False, pattern, pattern, limit),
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
                "WHERE scope_key = $1 AND quarantined = $2 AND category = $3 "
                "ORDER BY updated_at DESC LIMIT $4",
                (eff.scope_key, False, category, limit),
            )
        else:
            rows = await self._s.query(
                "SELECT * FROM memory_facts "
                "WHERE scope_key = $1 AND quarantined = $2 "
                "ORDER BY updated_at DESC LIMIT $3",
                (eff.scope_key, False, limit),
            )
        return self._filter_facts(rows, eff, current, consent_store)

    async def delete(self, key: str, *, scope: MemoryScope | None = None) -> bool:
        eff = _effective_scope(scope)
        row = await self._s.query_one(
            "SELECT id FROM memory_facts WHERE scope_key = $1 AND key = $2",
            (eff.scope_key, key),
        )
        if not row:
            return False
        fact_id = str(row["id"])
        deleted = await self._s.execute_returning_rowcount(
            "DELETE FROM memory_facts WHERE id = $1", (fact_id,)
        )
        if deleted > 0:
            await self.delete_embedding(fact_id)
            await self.invalidate_summaries(fact_id=fact_id, reason="source_deleted")
        return deleted > 0

    async def list_quarantined(self, *, limit: int = 200) -> list[MemoryFact]:
        rows = await self._s.query(
            "SELECT * FROM memory_facts WHERE quarantined = $1 ORDER BY updated_at DESC LIMIT $2",
            (True, limit),
        )
        return [self._row_to_fact(r) for r in rows]

    async def assign_scope(
        self, fact_id: str, scope: MemoryScope, *, consent_ref: str | None = None
    ) -> MemoryFact | None:
        row = await self._s.query_one("SELECT * FROM memory_facts WHERE id = $1", (fact_id,))
        if not row:
            return None
        updated_at = datetime.now(UTC)
        await self._s.execute(
            "UPDATE memory_facts SET scope_key = $1, profile_id = $2, account_id = $3, "
            "chat_id = $4, participant_id = $5, consent_ref = $6, quarantined = $7, updated_at = $8 "
            "WHERE id = $9",
            (
                scope.scope_key,
                scope.profile_id,
                scope.account_id,
                scope.chat_id,
                scope.participant_id,
                consent_ref,
                False,
                _iso(updated_at),
                fact_id,
            ),
        )
        new_row = await self._s.query_one("SELECT * FROM memory_facts WHERE id = $1", (fact_id,))
        await self.delete_embedding(fact_id)
        return self._row_to_fact(new_row) if new_row else None

    async def delete_by_scope(self, scope: MemoryScope) -> int:
        facts_deleted = await self._s.execute_returning_rowcount(
            "DELETE FROM memory_facts WHERE scope_key = $1", (scope.scope_key,)
        )
        ctx_deleted = await self._s.execute_returning_rowcount(
            "DELETE FROM memory_context_entries WHERE scope_key = $1", (scope.scope_key,)
        )
        await self._s.execute(
            "DELETE FROM memory_embeddings WHERE scope_key = $1", (scope.scope_key,)
        )
        await self._s.execute(
            "DELETE FROM memory_summaries WHERE scope_key = $1", (scope.scope_key,)
        )
        return facts_deleted + ctx_deleted

    async def prune_expired(self, *, now: datetime | None = None) -> int:
        cutoff = _iso(now or datetime.now(UTC))
        facts_pruned = await self._s.execute_returning_rowcount(
            "DELETE FROM memory_facts WHERE expires_at IS NOT NULL AND expires_at <= $1",
            (cutoff,),
        )
        ctx_pruned = await self._s.execute_returning_rowcount(
            "DELETE FROM memory_context_entries WHERE expires_at IS NOT NULL AND expires_at <= $1",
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
            ") VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12) "
            "ON CONFLICT(scope_key, dedup_key) DO UPDATE SET "
            "content = EXCLUDED.content, provenance_ref = EXCLUDED.provenance_ref, "
            "consent_ref = EXCLUDED.consent_ref, created_at = EXCLUDED.created_at, "
            "expires_at = EXCLUDED.expires_at",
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
                "WHERE scope_key = $1 AND id NOT IN ("
                "SELECT id FROM memory_context_entries "
                "WHERE scope_key = $2 ORDER BY created_at DESC, id DESC LIMIT $3"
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
            "SELECT * FROM memory_context_entries WHERE scope_key = $1 "
            "ORDER BY created_at ASC, id ASC",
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

    async def upsert_embedding(self, embedding: MemoryEmbedding) -> MemoryEmbedding:
        now = datetime.now(UTC)
        embedding.updated_at = now
        vector_literal = "[" + ",".join(str(float(x)) for x in embedding.vector) + "]"
        vector_json = json.dumps(list(embedding.vector))
        await self._s.execute(
            "INSERT INTO memory_embeddings ("
            "fact_id, scope_key, embedding_version, content_hash, "
            "dimensions, vector_json, vector_pg, updated_at"
            ") VALUES ($1, $2, $3, $4, $5, $6, $7, $8) "
            "ON CONFLICT(fact_id) DO UPDATE SET "
            "scope_key = EXCLUDED.scope_key, embedding_version = EXCLUDED.embedding_version, "
            "content_hash = EXCLUDED.content_hash, dimensions = EXCLUDED.dimensions, "
            "vector_json = EXCLUDED.vector_json, vector_pg = EXCLUDED.vector_pg, "
            "updated_at = EXCLUDED.updated_at",
            (
                embedding.fact_id,
                embedding.scope_key,
                embedding.embedding_version,
                embedding.content_hash,
                embedding.dimensions,
                vector_json,
                vector_literal if self._s.pgvector_enabled else vector_json,
                _iso(now),
            ),
        )
        return embedding

    async def get_embeddings_for_scope(
        self, scope: MemoryScope, *, embedding_version: str | None = None
    ) -> dict[str, MemoryEmbedding]:
        if embedding_version is not None:
            rows = await self._s.query(
                "SELECT * FROM memory_embeddings WHERE scope_key = $1 AND embedding_version = $2",
                (scope.scope_key, embedding_version),
            )
        else:
            rows = await self._s.query(
                "SELECT * FROM memory_embeddings WHERE scope_key = $1",
                (scope.scope_key,),
            )
        result: dict[str, MemoryEmbedding] = {}
        for row in rows:
            vec = [float(x) for x in _json_list(row["vector_json"])]
            emb = MemoryEmbedding(
                fact_id=str(row["fact_id"]),
                scope_key=str(row["scope_key"]),
                embedding_version=str(row["embedding_version"]),
                content_hash=str(row["content_hash"]),
                dimensions=int(row["dimensions"]),
                vector=vec,
                updated_at=_require_dt(row["updated_at"]),
            )
            result[emb.fact_id] = emb
        return result

    async def search_similar_embeddings(
        self,
        scope: MemoryScope,
        query_vector: Sequence[float],
        *,
        embedding_version: str,
        limit: int = 10,
    ) -> list[tuple[str, float]]:
        """Rank fact embeddings by cosine similarity (pgvector native or Python fallback)."""
        if self._s.pgvector_enabled:
            vec_lit = "[" + ",".join(str(float(x)) for x in query_vector) + "]"
            rows = await self._s.query(
                "SELECT fact_id, 1 - (vector_pg <=> $1::vector) AS score "
                "FROM memory_embeddings "
                "WHERE scope_key = $2 AND embedding_version = $3 AND vector_pg IS NOT NULL "
                "ORDER BY vector_pg <=> $4::vector LIMIT $5",
                (vec_lit, scope.scope_key, embedding_version, vec_lit, limit),
            )
            return [(str(r["fact_id"]), float(r["score"])) for r in rows]

        embs = await self.get_embeddings_for_scope(scope, embedding_version=embedding_version)
        scored = [
            (fact_id, _cosine_similarity(query_vector, emb.vector)) for fact_id, emb in embs.items()
        ]
        scored.sort(key=lambda item: item[1], reverse=True)
        return scored[:limit]

    async def delete_embedding(self, fact_id: str) -> bool:
        return (
            await self._s.execute_returning_rowcount(
                "DELETE FROM memory_embeddings WHERE fact_id = $1", (fact_id,)
            )
            > 0
        )

    async def put_summary(self, summary: MemorySummary) -> MemorySummary:
        now = datetime.now(UTC)
        summary.updated_at = now
        await self._s.execute(
            "INSERT INTO memory_summaries ("
            "id, scope_key, profile_id, account_id, chat_id, participant_id, "
            "summary_text, source_fact_ids, source_consent_refs, "
            "status, invalidation_reason, created_at, updated_at"
            ") VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13) "
            "ON CONFLICT(scope_key) DO UPDATE SET "
            "id = EXCLUDED.id, summary_text = EXCLUDED.summary_text, "
            "source_fact_ids = EXCLUDED.source_fact_ids, "
            "source_consent_refs = EXCLUDED.source_consent_refs, "
            "status = EXCLUDED.status, invalidation_reason = EXCLUDED.invalidation_reason, "
            "updated_at = EXCLUDED.updated_at",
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
            "SELECT * FROM memory_summaries WHERE scope_key = $1",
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
            "SELECT * FROM memory_summaries WHERE status = $1",
            (SummaryStatus.ACTIVE.value,),
        )
        now_iso = _iso(datetime.now(UTC))
        count = 0
        for row in rows:
            summary = self._row_to_summary(row)
            matches = (
                (scope is not None and summary.scope_key == scope.scope_key)
                or (consent_ref is not None and consent_ref in summary.source_consent_refs)
                or (fact_id is not None and fact_id in summary.source_fact_ids)
            )
            if matches:
                count += await self._s.execute_returning_rowcount(
                    "UPDATE memory_summaries SET status = $1, invalidation_reason = $2, "
                    "updated_at = $3 WHERE id = $4",
                    (SummaryStatus.INVALIDATED.value, reason, now_iso, summary.id),
                )
        return count

    async def reset_summary(self, scope: MemoryScope, *, reason: str = "owner_reset") -> bool:
        now_iso = _iso(datetime.now(UTC))
        updated = await self._s.execute_returning_rowcount(
            "UPDATE memory_summaries SET summary_text = '', source_fact_ids = '[]', "
            "source_consent_refs = '[]', status = $1, invalidation_reason = $2, "
            "updated_at = $3 WHERE scope_key = $4",
            (SummaryStatus.RESET.value, reason, now_iso, scope.scope_key),
        )
        return updated > 0

    @classmethod
    def _filter_facts(
        cls,
        rows: list[Mapping[str, Any]],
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
    def _row_to_fact(row: Mapping[str, Any]) -> MemoryFact:
        return MemoryFact(
            id=str(row["id"]),
            key=str(row["key"]),
            value=str(row["value"]),
            category=str(row["category"]),
            source=str(row["source"]),
            created_at=_require_dt(row["created_at"]),
            updated_at=_require_dt(row["updated_at"]),
            scope_key=str(row["scope_key"]),
            profile_id=str(row["profile_id"]),
            account_id=str(row["account_id"]),
            chat_id=str(row["chat_id"]) if row["chat_id"] is not None else None,
            participant_id=(
                str(row["participant_id"]) if row["participant_id"] is not None else None
            ),
            kind=MemoryKind(str(row["kind"])),
            provenance_ref=str(row["provenance_ref"]),
            consent_ref=str(row["consent_ref"]) if row["consent_ref"] is not None else None,
            expires_at=_parse_dt(row["expires_at"]),
            quarantined=bool(row["quarantined"]),
            embedding_version=(
                str(row["embedding_version"]) if row["embedding_version"] is not None else None
            ),
        )

    @staticmethod
    def _row_to_context(row: Mapping[str, Any]) -> RollingContextEntry:
        return RollingContextEntry(
            id=str(row["id"]),
            scope_key=str(row["scope_key"]),
            profile_id=str(row["profile_id"]),
            account_id=str(row["account_id"]),
            chat_id=str(row["chat_id"]),
            participant_id=(
                str(row["participant_id"]) if row["participant_id"] is not None else None
            ),
            dedup_key=str(row["dedup_key"]),
            content=str(row["content"]),
            provenance_ref=str(row["provenance_ref"]),
            consent_ref=str(row["consent_ref"]) if row["consent_ref"] is not None else None,
            created_at=_require_dt(row["created_at"]),
            expires_at=_parse_dt(row["expires_at"]),
        )

    @staticmethod
    def _row_to_summary(row: Mapping[str, Any]) -> MemorySummary:
        return MemorySummary(
            id=str(row["id"]),
            scope_key=str(row["scope_key"]),
            profile_id=str(row["profile_id"]),
            account_id=str(row["account_id"]),
            chat_id=str(row["chat_id"]) if row["chat_id"] is not None else None,
            participant_id=(
                str(row["participant_id"]) if row["participant_id"] is not None else None
            ),
            summary_text=str(row["summary_text"]),
            source_fact_ids=[str(x) for x in _json_list(row["source_fact_ids"])],
            source_consent_refs=[str(x) for x in _json_list(row["source_consent_refs"])],
            status=SummaryStatus(str(row["status"])),
            invalidation_reason=(
                str(row["invalidation_reason"]) if row["invalidation_reason"] is not None else None
            ),
            created_at=_require_dt(row["created_at"]),
            updated_at=_require_dt(row["updated_at"]),
        )


class _PgTaskRepo:
    _COLUMNS = (
        "id, name, prompt, kind, expression, timezone, enabled, next_run_at, "
        "last_run_at, last_status, last_error, run_count, created_at, "
        "owner, account_id, scope_key, revision, lease_owner, lease_until, attempt, max_attempts, "
        "idempotency_key, effect_dispatched, cancelled_at, cancelled_by, expires_at, "
        "consent_ref, metadata"
    )

    def __init__(self, store: PostgresStorage) -> None:
        self._s = store

    async def create(self, task: ScheduledTask) -> ScheduledTask:
        placeholders = ", ".join(f"${i}" for i in range(1, 29))
        await self._s.execute(
            # _COLUMNS is a class constant, never user input.
            f"INSERT INTO scheduled_tasks ({self._COLUMNS}) VALUES ({placeholders})",  # noqa: S608
            self._to_params(task),
        )
        return task

    async def get(self, task_id: str) -> ScheduledTask | None:
        row = await self._s.query_one("SELECT * FROM scheduled_tasks WHERE id = $1", (task_id,))
        return self._row_to_task(row) if row else None

    async def get_by_name(
        self, name: str, *, account_id: str | None = None
    ) -> ScheduledTask | None:
        if account_id is None:
            row = await self._s.query_one("SELECT * FROM scheduled_tasks WHERE name = $1", (name,))
        else:
            row = await self._s.query_one(
                "SELECT * FROM scheduled_tasks WHERE name = $1 AND account_id = $2",
                (name, account_id),
            )
        return self._row_to_task(row) if row else None

    async def list_all(
        self, *, enabled_only: bool = False, account_id: str | None = None
    ) -> list[ScheduledTask]:
        clauses: list[str] = []
        params: list[Any] = []
        if enabled_only:
            clauses.append(f"enabled = ${len(params) + 1}")
            params.append(True)
        if account_id is not None:
            clauses.append(f"account_id = ${len(params) + 1}")
            params.append(account_id)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM scheduled_tasks{where} ORDER BY name"  # noqa: S608
        return [self._row_to_task(r) for r in await self._s.query(sql, tuple(params))]

    async def due(
        self, now: datetime, *, limit: int = 10, account_id: str | None = None
    ) -> list[ScheduledTask]:
        if account_id is None:
            rows = await self._s.query(
                "SELECT * FROM scheduled_tasks WHERE enabled = $1 AND next_run_at IS NOT NULL "
                "AND next_run_at <= $2 ORDER BY next_run_at LIMIT $3",
                (True, _iso(now), limit),
            )
        else:
            rows = await self._s.query(
                "SELECT * FROM scheduled_tasks WHERE enabled = $1 AND account_id = $2 "
                "AND next_run_at IS NOT NULL AND next_run_at <= $3 ORDER BY next_run_at LIMIT $4",
                (True, account_id, _iso(now), limit),
            )
        return [self._row_to_task(r) for r in rows]

    async def update(self, task: ScheduledTask) -> ScheduledTask:
        await self._s.execute(
            "UPDATE scheduled_tasks SET name=$1, prompt=$2, kind=$3, expression=$4, timezone=$5, "
            "enabled=$6, next_run_at=$7, last_run_at=$8, last_status=$9, last_error=$10, "
            "run_count=$11, owner=$12, account_id=$13, scope_key=$14, revision=$15, "
            "lease_owner=$16, lease_until=$17, attempt=$18, max_attempts=$19, "
            "idempotency_key=$20, effect_dispatched=$21, cancelled_at=$22, "
            "cancelled_by=$23, expires_at=$24, consent_ref=$25, metadata=$26 WHERE id=$27",
            (
                task.name,
                task.prompt,
                task.kind.value,
                task.expression,
                task.timezone,
                bool(task.enabled),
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
                bool(task.effect_dispatched),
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
                "DELETE FROM scheduled_tasks WHERE id = $1", (task_id,)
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
        now_iso = _iso(now)
        lease_iso = _iso(now + timedelta(seconds=max(1.0, lease_seconds)))
        effective_key = idempotency_key or uuid.uuid4().hex
        async with self._s.pool.transaction() as conn:
            if idempotency_key is not None:
                cur_existing = await conn.execute(
                    "SELECT 1 FROM task_runs WHERE task_id = $1 AND idempotency_key = $2",
                    (task_id, idempotency_key),
                )
                if await cur_existing.fetchone() is not None:
                    return False

            cur_lock = await conn.execute(
                "SELECT id FROM scheduled_tasks WHERE id = $1 FOR UPDATE SKIP LOCKED",
                (task_id,),
            )
            if await cur_lock.fetchone() is None:
                return False

            cur_upd = await conn.execute(
                "UPDATE scheduled_tasks SET last_run_at = $1, last_status = $2, next_run_at = NULL, "
                "lease_owner = $3, lease_until = $4, revision = revision + 1, "
                "attempt = attempt + 1, idempotency_key = $5, effect_dispatched = $6 "
                "WHERE id = $7 AND enabled = $8 AND cancelled_at IS NULL "
                "AND (last_status IS NULL OR last_status NOT IN ($9, $10)) "
                "AND next_run_at IS NOT NULL AND next_run_at <= $11 "
                "AND (lease_until IS NULL OR lease_until <= $12)",
                (
                    now_iso,
                    TaskStatus.RUNNING.value,
                    lease_owner,
                    lease_iso,
                    effective_key,
                    False,
                    task_id,
                    True,
                    TaskStatus.UNKNOWN_EFFECT.value,
                    TaskStatus.CANCELLED.value,
                    now_iso,
                    now_iso,
                ),
            )
            if cur_upd.rowcount <= 0:
                return False

            cur_att = await conn.execute(
                "SELECT attempt FROM scheduled_tasks WHERE id = $1", (task_id,)
            )
            att_row = await cur_att.fetchone()
            attempt_num = int(att_row["attempt"]) if att_row else 1

            await conn.execute(
                "INSERT INTO task_runs (run_id, task_id, idempotency_key, attempt, "
                "lease_owner, state, effect_dispatched, started_at) "
                "VALUES ($1, $2, $3, $4, $5, $6, $7, $8)",
                (
                    uuid.uuid4().hex,
                    task_id,
                    effective_key,
                    attempt_num,
                    lease_owner,
                    TaskStatus.RUNNING.value,
                    False,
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
            "UPDATE scheduled_tasks SET lease_until = $1, revision = revision + 1 "
            "WHERE id = $2 AND lease_owner = $3 AND revision = $4 AND last_status = $5",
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
        async with self._s.pool.transaction() as conn:
            if revision is not None:
                cur = await conn.execute(
                    "UPDATE scheduled_tasks SET effect_dispatched = $1, revision = revision + 1 "
                    "WHERE id = $2 AND revision = $3 AND last_status = $4",
                    (True, task_id, revision, TaskStatus.RUNNING.value),
                )
            else:
                cur = await conn.execute(
                    "UPDATE scheduled_tasks SET effect_dispatched = $1, revision = revision + 1 "
                    "WHERE id = $2 AND last_status = $3",
                    (True, task_id, TaskStatus.RUNNING.value),
                )
            if cur.rowcount <= 0:
                return False
            if idempotency_key is not None:
                await conn.execute(
                    "UPDATE task_runs SET effect_dispatched = $1 "
                    "WHERE task_id = $2 AND idempotency_key = $3",
                    (True, task_id, idempotency_key),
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
            "UPDATE scheduled_tasks SET enabled = $1, last_status = $2, last_error = $3, "
            "next_run_at = NULL, lease_owner = NULL, lease_until = NULL, "
            "cancelled_at = $4, cancelled_by = $5, revision = revision + 1 "
            "WHERE id = $6 AND (last_status IS NULL OR last_status != $7)",
            (
                False,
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
                "SELECT * FROM scheduled_tasks WHERE last_status = $1 "
                "AND lease_until IS NOT NULL AND lease_until <= $2",
                (TaskStatus.RUNNING.value, now_iso),
            )
        else:
            rows = await self._s.query(
                "SELECT * FROM scheduled_tasks WHERE last_status = $1 AND account_id = $2 "
                "AND lease_until IS NOT NULL AND lease_until <= $3",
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
            bool(task.enabled),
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
            bool(task.effect_dispatched),
            _iso(task.cancelled_at),
            task.cancelled_by,
            _iso(task.expires_at),
            task.consent_ref,
            json.dumps(task.metadata),
        )

    @staticmethod
    def _row_to_task(row: Mapping[str, Any]) -> ScheduledTask:
        return ScheduledTask(
            id=str(row["id"]),
            name=str(row["name"]),
            prompt=str(row["prompt"]),
            kind=ScheduleKind(str(row["kind"])),
            expression=str(row["expression"]),
            timezone=str(row["timezone"]),
            enabled=bool(row["enabled"]),
            next_run_at=_parse_dt(row["next_run_at"]),
            last_run_at=_parse_dt(row["last_run_at"]),
            last_status=TaskStatus(str(row["last_status"])) if row["last_status"] else None,
            last_error=str(row["last_error"]) if row["last_error"] is not None else None,
            run_count=int(row["run_count"]),
            created_at=_require_dt(row["created_at"]),
            owner=str(row["owner"]),
            account_id=str(row.get("account_id") or "default"),
            scope_key=str(row["scope_key"]),
            revision=int(row["revision"]),
            lease_owner=str(row["lease_owner"]) if row["lease_owner"] is not None else None,
            lease_until=_parse_dt(row["lease_until"]),
            attempt=int(row["attempt"]),
            max_attempts=int(row["max_attempts"]),
            idempotency_key=(
                str(row["idempotency_key"]) if row["idempotency_key"] is not None else None
            ),
            effect_dispatched=bool(row["effect_dispatched"]),
            cancelled_at=_parse_dt(row["cancelled_at"]),
            cancelled_by=(str(row["cancelled_by"]) if row["cancelled_by"] is not None else None),
            expires_at=_parse_dt(row["expires_at"]),
            consent_ref=str(row["consent_ref"]) if row["consent_ref"] is not None else None,
            metadata=_json_dict(row["metadata"]),
        )


class _PgWatchRepo:
    _COLUMNS = (
        "id, chat_id, account_id, chat_title, instruction, senders, enabled, created_at, "
        "expires_at, max_replies, reply_count, last_reply_at, stopped_because, metadata"
    )

    def __init__(self, store: PostgresStorage) -> None:
        self._s = store

    async def create(self, watch: ChatWatch) -> ChatWatch:
        await self._s.execute(
            "DELETE FROM chat_watches WHERE chat_id = $1 AND account_id = $2",
            (watch.chat_id, watch.account_id),
        )
        placeholders = ", ".join(f"${i}" for i in range(1, 15))
        await self._s.execute(
            # _COLUMNS is a class constant, never user input.
            f"INSERT INTO chat_watches ({self._COLUMNS}) VALUES ({placeholders})",  # noqa: S608
            self._to_params(watch),
        )
        return watch

    async def get(self, watch_id: str) -> ChatWatch | None:
        row = await self._s.query_one("SELECT * FROM chat_watches WHERE id = $1", (watch_id,))
        return self._row_to_watch(row) if row else None

    async def for_chat(self, chat_id: int, *, account_id: str | None = None) -> ChatWatch | None:
        if account_id is None:
            row = await self._s.query_one(
                "SELECT * FROM chat_watches WHERE chat_id IN ($1, 0) AND enabled = $2 "
                "ORDER BY chat_id = 0 ASC LIMIT 1",
                (chat_id, True),
            )
        else:
            row = await self._s.query_one(
                "SELECT * FROM chat_watches WHERE account_id = $1 "
                "AND chat_id IN ($2, 0) AND enabled = $3 ORDER BY chat_id = 0 ASC LIMIT 1",
                (account_id, chat_id, True),
            )
        return self._row_to_watch(row) if row else None

    async def list_all(
        self, *, enabled_only: bool = False, account_id: str | None = None
    ) -> list[ChatWatch]:
        clauses: list[str] = []
        params: list[Any] = []
        if enabled_only:
            clauses.append(f"enabled = ${len(params) + 1}")
            params.append(True)
        if account_id is not None:
            clauses.append(f"account_id = ${len(params) + 1}")
            params.append(account_id)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM chat_watches{where} ORDER BY created_at DESC"  # noqa: S608
        return [self._row_to_watch(r) for r in await self._s.query(sql, tuple(params))]

    async def update(self, watch: ChatWatch) -> ChatWatch:
        await self._s.execute(
            "UPDATE chat_watches SET chat_id=$1, account_id=$2, chat_title=$3, instruction=$4, "
            "senders=$5, enabled=$6, expires_at=$7, max_replies=$8, reply_count=$9, "
            "last_reply_at=$10, stopped_because=$11, metadata=$12 WHERE id=$13",
            (
                watch.chat_id,
                watch.account_id,
                watch.chat_title,
                watch.instruction,
                json.dumps(watch.senders),
                bool(watch.enabled),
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
                "DELETE FROM chat_watches WHERE id = $1", (watch_id,)
            )
            > 0
        )

    async def disable_all(self, *, reason: str, account_id: str | None = None) -> int:
        if account_id is None:
            return await self._s.execute_returning_rowcount(
                "UPDATE chat_watches SET enabled = $1, stopped_because = $2 WHERE enabled = $3",
                (False, reason, True),
            )
        return await self._s.execute_returning_rowcount(
            "UPDATE chat_watches SET enabled = $1, stopped_because = $2 "
            "WHERE enabled = $3 AND account_id = $4",
            (False, reason, True, account_id),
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
            bool(watch.enabled),
            _iso(watch.created_at),
            _iso(watch.expires_at),
            watch.max_replies,
            watch.reply_count,
            _iso(watch.last_reply_at),
            watch.stopped_because,
            json.dumps(watch.metadata),
        )

    @staticmethod
    def _row_to_watch(row: Mapping[str, Any]) -> ChatWatch:
        senders = _json_list(row["senders"])
        return ChatWatch(
            id=str(row["id"]),
            chat_id=int(row["chat_id"]),
            account_id=str(row.get("account_id") or "default"),
            chat_title=str(row["chat_title"]),
            instruction=str(row["instruction"]),
            senders=[int(s) for s in senders if isinstance(s, int | str)],
            enabled=bool(row["enabled"]),
            created_at=_require_dt(row["created_at"]),
            expires_at=_parse_dt(row["expires_at"]),
            max_replies=int(row["max_replies"]),
            reply_count=int(row["reply_count"]),
            last_reply_at=_parse_dt(row["last_reply_at"]),
            stopped_because=(
                str(row["stopped_because"]) if row["stopped_because"] is not None else None
            ),
            metadata=_json_dict(row["metadata"]),
        )


class _PgAuditRepo:
    def __init__(self, store: PostgresStorage) -> None:
        self._s = store

    async def record(self, entry: AuditEntry) -> None:
        await self._s.execute(
            "INSERT INTO audit_log (id, run_id, conversation_id, account_id, timestamp, method, "
            "risk, decision, target, argument_digest, argument_preview, succeeded, error, "
            "duration_ms, suspicion, origin) "
            "VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16)",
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
                bool(entry.succeeded),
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
            clauses.append(f"run_id = ${len(params) + 1}")
            params.append(run_id)
        if account_id is not None:
            clauses.append(f"account_id = ${len(params) + 1}")
            params.append(account_id)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        sql = f"SELECT * FROM audit_log{where} ORDER BY timestamp DESC LIMIT ${len(params)}"  # noqa: S608
        rows = await self._s.query(sql, tuple(params))
        return [self._row_to_entry(r) for r in rows]

    async def prune(self, older_than: datetime) -> int:
        return await self._s.execute_returning_rowcount(
            "DELETE FROM audit_log WHERE timestamp < $1", (_iso(older_than),)
        )

    @staticmethod
    def _row_to_entry(row: Mapping[str, Any]) -> AuditEntry:
        return AuditEntry(
            id=str(row["id"]),
            run_id=str(row["run_id"]),
            conversation_id=(
                str(row["conversation_id"]) if row["conversation_id"] is not None else None
            ),
            account_id=str(row.get("account_id") or "default"),
            timestamp=_require_dt(row["timestamp"]),
            method=str(row["method"]),
            risk=str(row["risk"]),
            decision=str(row["decision"]),
            target=str(row["target"]) if row["target"] is not None else None,
            argument_digest=str(row["argument_digest"]),
            argument_preview=(
                str(row["argument_preview"]) if row["argument_preview"] is not None else None
            ),
            succeeded=bool(row["succeeded"]),
            error=str(row["error"]) if row["error"] is not None else None,
            duration_ms=float(row["duration_ms"]),
            suspicion=float(row["suspicion"] or 0.0),
            origin=str(row["origin"]),
        )


class _PgPersonaRepo:
    def __init__(self, store: PostgresStorage) -> None:
        self._s = store

    async def save_profile(self, profile: PersonaProfile) -> PersonaProfile:
        await self._s.execute(
            "INSERT INTO personas ("
            "persona_id, version, name, role_description, style_rules, tone, "
            "conversation_language, status, created_by, created_at, updated_at"
            ") VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11) "
            "ON CONFLICT(persona_id, version) DO UPDATE SET "
            "name = EXCLUDED.name, role_description = EXCLUDED.role_description, "
            "style_rules = EXCLUDED.style_rules, tone = EXCLUDED.tone, "
            "conversation_language = EXCLUDED.conversation_language, "
            "status = EXCLUDED.status, updated_at = EXCLUDED.updated_at",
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
            "SELECT * FROM personas WHERE persona_id = $1 AND version = $2",
            (persona_id, version),
        )
        return self._row_to_profile(row) if row else None

    async def get_latest_profile(
        self, persona_id: str, *, active_only: bool = False
    ) -> PersonaProfile | None:
        if active_only:
            row = await self._s.query_one(
                "SELECT * FROM personas WHERE persona_id = $1 AND status = $2 "
                "ORDER BY version DESC LIMIT 1",
                (persona_id, PersonaStatus.ACTIVE.value),
            )
        else:
            row = await self._s.query_one(
                "SELECT * FROM personas WHERE persona_id = $1 ORDER BY version DESC LIMIT 1",
                (persona_id,),
            )
        return self._row_to_profile(row) if row else None

    async def list_profiles(self) -> list[PersonaProfile]:
        rows = await self._s.query("SELECT * FROM personas ORDER BY persona_id ASC, version DESC")
        return [self._row_to_profile(r) for r in rows]

    async def assign(self, assignment: PersonaAssignment) -> PersonaAssignment:
        await self._s.execute(
            "INSERT INTO persona_assignments ("
            "scope_key, persona_id, persona_version, override_style, "
            "override_language, assigned_by, assigned_at"
            ") VALUES ($1, $2, $3, $4, $5, $6, $7) "
            "ON CONFLICT(scope_key) DO UPDATE SET "
            "persona_id = EXCLUDED.persona_id, persona_version = EXCLUDED.persona_version, "
            "override_style = EXCLUDED.override_style, "
            "override_language = EXCLUDED.override_language, "
            "assigned_by = EXCLUDED.assigned_by, assigned_at = EXCLUDED.assigned_at",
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
            "SELECT * FROM persona_assignments WHERE scope_key = $1", (scope_key,)
        )
        return self._row_to_assignment(row) if row else None

    async def remove_assignment(self, scope_key: str) -> bool:
        return (
            await self._s.execute_returning_rowcount(
                "DELETE FROM persona_assignments WHERE scope_key = $1", (scope_key,)
            )
            > 0
        )

    async def add_example(self, example: PersonaExample) -> PersonaExample:
        await self._s.execute(
            "INSERT INTO persona_examples ("
            "example_id, persona_id, scope_key, user_input, assistant_reply, "
            "source, consent_ref, created_at"
            ") VALUES ($1, $2, $3, $4, $5, $6, $7, $8) "
            "ON CONFLICT(example_id) DO UPDATE SET "
            "user_input = EXCLUDED.user_input, assistant_reply = EXCLUDED.assistant_reply, "
            "source = EXCLUDED.source, consent_ref = EXCLUDED.consent_ref",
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
            "SELECT * FROM persona_examples WHERE persona_id = $1 AND scope_key = $2 "
            "ORDER BY created_at ASC LIMIT $3",
            (persona_id, scope_key, limit),
        )
        return [self._row_to_example(r) for r in rows]

    async def remove_example(self, example_id: str) -> bool:
        return (
            await self._s.execute_returning_rowcount(
                "DELETE FROM persona_examples WHERE example_id = $1", (example_id,)
            )
            > 0
        )

    @staticmethod
    def _row_to_profile(row: Mapping[str, Any]) -> PersonaProfile:
        return PersonaProfile(
            persona_id=str(row["persona_id"]),
            version=int(row["version"]),
            name=str(row["name"]),
            role_description=str(row["role_description"]),
            style_rules=str(row["style_rules"]),
            tone=str(row["tone"]),
            conversation_language=str(row["conversation_language"]),
            status=PersonaStatus(str(row["status"])),
            created_by=str(row["created_by"]),
            created_at=_require_dt(row["created_at"]),
            updated_at=_require_dt(row["updated_at"]),
        )

    @staticmethod
    def _row_to_assignment(row: Mapping[str, Any]) -> PersonaAssignment:
        return PersonaAssignment(
            scope_key=str(row["scope_key"]),
            persona_id=str(row["persona_id"]),
            persona_version=(
                int(row["persona_version"]) if row["persona_version"] is not None else None
            ),
            override_style=(
                str(row["override_style"]) if row["override_style"] is not None else None
            ),
            override_language=(
                str(row["override_language"]) if row["override_language"] is not None else None
            ),
            assigned_by=str(row["assigned_by"]),
            assigned_at=_require_dt(row["assigned_at"]),
        )

    @staticmethod
    def _row_to_example(row: Mapping[str, Any]) -> PersonaExample:
        return PersonaExample(
            example_id=str(row["example_id"]),
            persona_id=str(row["persona_id"]),
            scope_key=str(row["scope_key"]),
            user_input=str(row["user_input"]),
            assistant_reply=str(row["assistant_reply"]),
            source=ExampleSource(str(row["source"])),
            consent_ref=str(row["consent_ref"]) if row["consent_ref"] is not None else None,
            created_at=_require_dt(row["created_at"]),
        )


class _PgSubscriptionRepo:
    def __init__(self, store: PostgresStorage) -> None:
        self._s = store

    async def create(self, subscription: EventSubscription) -> EventSubscription:
        await self._s.execute(
            "INSERT INTO event_subscriptions ("
            "id, scope_key, account_id, chat_id, owner, event_type, "
            "filter_terms_json, filter_enabled, enabled, cursor_message_id, last_event_at, "
            "expires_at, quota_limit, quota_used, paused, pause_reason, digest_mode, "
            "draft_allowed, consent_ref, created_at, updated_at"
            ") VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, "
            "$17, $18, $19, $20, $21)",
            (
                subscription.id,
                subscription.scope_key,
                subscription.account_id,
                subscription.chat_id,
                subscription.owner,
                subscription.event_type,
                json.dumps(subscription.filter_terms, ensure_ascii=False),
                bool(subscription.filter_enabled),
                bool(subscription.enabled),
                subscription.cursor_message_id,
                _iso(subscription.last_event_at),
                _iso(subscription.expires_at),
                subscription.quota_limit,
                subscription.quota_used,
                bool(subscription.paused),
                subscription.pause_reason,
                bool(subscription.digest_mode),
                bool(subscription.draft_allowed),
                subscription.consent_ref,
                _iso(subscription.created_at),
                _iso(subscription.updated_at),
            ),
        )
        return subscription

    async def get(self, subscription_id: str) -> EventSubscription | None:
        row = await self._s.query_one(
            "SELECT * FROM event_subscriptions WHERE id = $1", (subscription_id,)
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
            "WHERE account_id = $1 AND chat_id = $2 AND event_type = $3 "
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
            clauses.append(f"enabled = ${len(params) + 1}")
            params.append(True)
        if account_id is not None:
            clauses.append(f"account_id = ${len(params) + 1}")
            params.append(account_id)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM event_subscriptions{where} ORDER BY created_at DESC"  # noqa: S608
        return [self._row_to_subscription(r) for r in await self._s.query(sql, tuple(params))]

    async def update(self, subscription: EventSubscription) -> EventSubscription:
        await self._s.execute(
            "UPDATE event_subscriptions SET scope_key=$1, account_id=$2, chat_id=$3, owner=$4, "
            "event_type=$5, filter_terms_json=$6, filter_enabled=$7, enabled=$8, "
            "cursor_message_id=$9, last_event_at=$10, expires_at=$11, quota_limit=$12, "
            "quota_used=$13, paused=$14, pause_reason=$15, digest_mode=$16, draft_allowed=$17, "
            "consent_ref=$18, updated_at=$19 WHERE id=$20",
            (
                subscription.scope_key,
                subscription.account_id,
                subscription.chat_id,
                subscription.owner,
                subscription.event_type,
                json.dumps(subscription.filter_terms, ensure_ascii=False),
                bool(subscription.filter_enabled),
                bool(subscription.enabled),
                subscription.cursor_message_id,
                _iso(subscription.last_event_at),
                _iso(subscription.expires_at),
                subscription.quota_limit,
                subscription.quota_used,
                bool(subscription.paused),
                subscription.pause_reason,
                bool(subscription.digest_mode),
                bool(subscription.draft_allowed),
                subscription.consent_ref,
                _iso(subscription.updated_at),
                subscription.id,
            ),
        )
        return subscription

    async def claim_event(self, event: SubscriptionEventRecord) -> SubscriptionEventRecord | None:
        rowcount = await self._s.execute_returning_rowcount(
            "INSERT INTO subscription_events ("
            "id, subscription_id, scope_key, event_key, message_id, matched_term, "
            "state, summary_text, draft_text, created_at, updated_at"
            ") VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11) "
            "ON CONFLICT(subscription_id, event_key) DO NOTHING",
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
        return event if rowcount > 0 else None

    async def update_event(self, event: SubscriptionEventRecord) -> SubscriptionEventRecord:
        await self._s.execute(
            "UPDATE subscription_events SET matched_term=$1, state=$2, summary_text=$3, "
            "draft_text=$4, updated_at=$5 WHERE id=$6",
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
            "SELECT * FROM subscription_events WHERE subscription_id = $1 "
            "ORDER BY message_id ASC LIMIT $2",
            (subscription_id, limit),
        )
        return [self._row_to_event(r) for r in rows]

    @staticmethod
    def _row_to_subscription(row: Mapping[str, Any]) -> EventSubscription:
        terms = _json_list(row["filter_terms_json"])
        return EventSubscription(
            id=str(row["id"]),
            scope_key=str(row["scope_key"]),
            account_id=str(row["account_id"]),
            chat_id=int(row["chat_id"]),
            owner=str(row["owner"]),
            event_type=str(row["event_type"]),
            filter_terms=[str(t) for t in terms],
            filter_enabled=bool(row["filter_enabled"]),
            enabled=bool(row["enabled"]),
            cursor_message_id=int(row["cursor_message_id"]),
            last_event_at=_parse_dt(row["last_event_at"]),
            expires_at=_parse_dt(row["expires_at"]),
            quota_limit=int(row["quota_limit"]),
            quota_used=int(row["quota_used"]),
            paused=bool(row["paused"]),
            pause_reason=str(row["pause_reason"]) if row["pause_reason"] is not None else None,
            digest_mode=bool(row["digest_mode"]),
            draft_allowed=bool(row["draft_allowed"]),
            consent_ref=str(row["consent_ref"]) if row["consent_ref"] is not None else None,
            created_at=_require_dt(row["created_at"]),
            updated_at=_require_dt(row["updated_at"]),
        )

    @staticmethod
    def _row_to_event(row: Mapping[str, Any]) -> SubscriptionEventRecord:
        return SubscriptionEventRecord(
            id=str(row["id"]),
            subscription_id=str(row["subscription_id"]),
            scope_key=str(row["scope_key"]),
            event_key=str(row["event_key"]),
            message_id=int(row["message_id"]),
            matched_term=str(row["matched_term"]) if row["matched_term"] is not None else None,
            state=SubscriptionEventState(str(row["state"])),
            summary_text=str(row["summary_text"]) if row["summary_text"] is not None else None,
            draft_text=str(row["draft_text"]) if row["draft_text"] is not None else None,
            created_at=_require_dt(row["created_at"]),
            updated_at=_require_dt(row["updated_at"]),
        )


class _PgNotificationRepo:
    def __init__(self, store: PostgresStorage) -> None:
        self._s = store

    async def enqueue(self, notification: OwnerNotification) -> OwnerNotification:
        rowcount = await self._s.execute_returning_rowcount(
            "INSERT INTO owner_notifications ("
            "id, subscription_id, scope_key, recipient_id, dedup_key, event_type, "
            "title_ru, body_ru, state, attempts, max_attempts, effect_dispatched, "
            "expires_at, next_attempt_at, last_error, created_at, updated_at, sent_at"
            ") VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, "
            "$17, $18) ON CONFLICT(dedup_key) DO NOTHING",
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
                bool(notification.effect_dispatched),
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
            "SELECT * FROM owner_notifications WHERE id = $1", (notification_id,)
        )
        return self._row_to_notification(row) if row else None

    async def get_by_dedup_key(self, dedup_key: str) -> OwnerNotification | None:
        row = await self._s.query_one(
            "SELECT * FROM owner_notifications WHERE dedup_key = $1", (dedup_key,)
        )
        return self._row_to_notification(row) if row else None

    async def list_due(self, *, now: datetime, limit: int = 50) -> list[OwnerNotification]:
        now_iso = _iso(now)
        rows = await self._s.query(
            "SELECT * FROM owner_notifications "
            "WHERE state = 'pending' AND (next_attempt_at IS NULL OR next_attempt_at <= $1) "
            "ORDER BY created_at ASC LIMIT $2",
            (now_iso, limit),
        )
        return [self._row_to_notification(r) for r in rows]

    async def list_by_state(
        self, state: NotificationState, *, limit: int = 100
    ) -> list[OwnerNotification]:
        rows = await self._s.query(
            "SELECT * FROM owner_notifications WHERE state = $1 ORDER BY created_at ASC LIMIT $2",
            (state.value, limit),
        )
        return [self._row_to_notification(r) for r in rows]

    async def update(self, notification: OwnerNotification) -> OwnerNotification:
        await self._s.execute(
            "UPDATE owner_notifications SET state=$1, attempts=$2, effect_dispatched=$3, "
            "next_attempt_at=$4, last_error=$5, updated_at=$6, sent_at=$7 WHERE id=$8",
            (
                notification.state.value,
                notification.attempts,
                bool(notification.effect_dispatched),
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
            "UPDATE owner_notifications SET state=$1, last_error=$2, updated_at=$3 "
            "WHERE subscription_id = $4 AND state = $5",
            (
                NotificationState.CANCELLED.value,
                reason,
                _iso(now),
                subscription_id,
                NotificationState.PENDING.value,
            ),
        )

    @staticmethod
    def _row_to_notification(row: Mapping[str, Any]) -> OwnerNotification:
        return OwnerNotification(
            id=str(row["id"]),
            subscription_id=(
                str(row["subscription_id"]) if row["subscription_id"] is not None else None
            ),
            scope_key=str(row["scope_key"]),
            recipient_id=int(row["recipient_id"]),
            dedup_key=str(row["dedup_key"]),
            event_type=str(row["event_type"]),
            title_ru=str(row["title_ru"]),
            body_ru=str(row["body_ru"]),
            state=NotificationState(str(row["state"])),
            attempts=int(row["attempts"]),
            max_attempts=int(row["max_attempts"]),
            effect_dispatched=bool(row["effect_dispatched"]),
            expires_at=_parse_dt(row["expires_at"]),
            next_attempt_at=_parse_dt(row["next_attempt_at"]),
            last_error=str(row["last_error"]) if row["last_error"] is not None else None,
            created_at=_require_dt(row["created_at"]),
            updated_at=_require_dt(row["updated_at"]),
            sent_at=_parse_dt(row["sent_at"]),
        )
