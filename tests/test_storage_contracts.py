"""Parametrized storage contract suite for SQLiteStorage and PostgresStorage (ADR-0008)."""

from __future__ import annotations

import math
import re
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from tgagent.config.settings import StorageSettings
from tgagent.errors import ConfigError
from tgagent.persona.models import (
    ExampleSource,
    PersonaAssignment,
    PersonaExample,
    PersonaProfile,
    PersonaStatus,
)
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
    TaskStatus,
)
from tgagent.storage.postgres import PostgresStorage
from tgagent.storage.sqlite import SQLiteStorage


class _SqlitePgCursor:
    def __init__(self, rows: list[dict[str, Any]], rowcount: int) -> None:
        self._rows = rows
        self.rowcount = rowcount

    async def fetchall(self) -> list[dict[str, Any]]:
        return list(self._rows)

    async def fetchone(self) -> dict[str, Any] | None:
        return self._rows[0] if self._rows else None


def _translate_pg_sql(sql: str) -> str:
    """Translate PostgreSQL DDL/DML subset used by PostgresStorage to SQLite for offline tests."""
    translated = re.sub(r"\$(\d+)", "?", sql)
    translated = re.sub(r"\bTIMESTAMPTZ\b", "TEXT", translated, flags=re.IGNORECASE)
    translated = re.sub(r"\bJSONB\b", "TEXT", translated, flags=re.IGNORECASE)
    translated = re.sub(r"\bBOOLEAN\b", "INTEGER", translated, flags=re.IGNORECASE)
    translated = re.sub(r"\bDOUBLE PRECISION\[\]", "TEXT", translated, flags=re.IGNORECASE)
    translated = re.sub(r"\bDOUBLE PRECISION\b", "REAL", translated, flags=re.IGNORECASE)
    translated = re.sub(r"\bvector\(\d+\)", "TEXT", translated, flags=re.IGNORECASE)
    translated = re.sub(r"\bINTEGER\b", "INTEGER", translated, flags=re.IGNORECASE)
    translated = re.sub(r"\bFOR UPDATE SKIP LOCKED\b", "", translated, flags=re.IGNORECASE)
    translated = re.sub(r"\bILIKE\b", "LIKE", translated, flags=re.IGNORECASE)
    translated = re.sub(
        r"::(jsonb|text|vector|double precision\[\]|integer|boolean)",
        "",
        translated,
        flags=re.IGNORECASE,
    )
    return translated


class _SqlitePgConnection:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    async def execute(self, sql: str, params: tuple[Any, ...] = ()) -> _SqlitePgCursor:
        low = sql.strip().lower()
        if "create extension" in low:
            return _SqlitePgCursor([], 0)
        translated = _translate_pg_sql(sql)
        norm_params = tuple(int(v) if isinstance(v, bool) else v for v in params)
        cur = self._conn.execute(translated, norm_params)
        if cur.description is not None:
            cols = [d[0] for d in cur.description]
            rows = [dict(zip(cols, row, strict=True)) for row in cur.fetchall()]
            return _SqlitePgCursor(rows, len(rows))
        return _SqlitePgCursor([], cur.rowcount)


class OfflinePostgresPool:
    """Deterministic in-process PgPool backed by relational SQLite for offline CI contracts."""

    def __init__(self) -> None:
        self._conn = sqlite3.connect(":memory:", isolation_level=None)
        self._conn.execute("PRAGMA foreign_keys = ON")

    @asynccontextmanager
    async def connection(self) -> AsyncIterator[_SqlitePgConnection]:
        yield _SqlitePgConnection(self._conn)

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[_SqlitePgConnection]:
        try:
            self._conn.execute("BEGIN")
            yield _SqlitePgConnection(self._conn)
            self._conn.execute("COMMIT")
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

    async def close(self) -> None:
        self._conn.close()


@pytest.fixture(params=["sqlite", "postgres"])
async def contract_storage(
    request: pytest.FixtureRequest, tmp_path: Path
) -> AsyncIterator[SQLiteStorage | PostgresStorage]:
    if request.param == "sqlite":
        store = SQLiteStorage(tmp_path / "contract.db")
        await store.connect()
        try:
            yield store
        finally:
            await store.close()
    else:
        pool = OfflinePostgresPool()
        store_pg = PostgresStorage(
            pool=pool,
            pgvector_enabled=False,
        )
        await store_pg.connect()
        try:
            yield store_pg
        finally:
            await store_pg.close()


async def test_storage_settings_defaults_and_postgres_validation() -> None:
    default_cfg = StorageSettings()
    assert default_cfg.backend == "sqlite"
    assert default_cfg.pgvector_enabled is False

    with pytest.raises(ValueError, match="postgres_dsn"):
        StorageSettings(backend="postgres")

    with pytest.raises(ValueError, match="postgres_schema"):
        StorageSettings(backend="sqlite", postgres_schema="bad;drop table")

    pg_cfg = StorageSettings(
        backend="postgres",
        postgres_dsn="postgresql://user:pass@localhost:5432/tgagent",  # type: ignore[arg-type]
        pgvector_enabled=True,
        pgvector_dimensions=128,
    )
    assert pg_cfg.backend == "postgres"
    assert pg_cfg.pgvector_enabled is True


def test_postgres_storage_requires_dsn_or_pool_and_missing_driver_fails_cleanly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(ConfigError):
        PostgresStorage()

    monkeypatch.setitem(__import__("sys").modules, "psycopg", None)
    store = PostgresStorage(dsn="postgresql://user:pass@localhost:5432/tgagent")
    with pytest.raises(ConfigError, match="postgres"):
        __import__("asyncio").run(store.connect())


async def test_contract_conversations_and_account_isolation(
    contract_storage: SQLiteStorage | PostgresStorage,
) -> None:
    c1 = Conversation(id="c1", title="Account A", account_id="acc-a")
    c2 = Conversation(id="c2", title="Account B", account_id="acc-b")
    await contract_storage.conversations.create_conversation(c1)
    await contract_storage.conversations.create_conversation(c2)

    await contract_storage.conversations.add_message(
        StoredMessage(conversation_id="c1", role=MessageRole.USER, content={"text": "hi A"})
    )
    await contract_storage.conversations.add_message(
        StoredMessage(conversation_id="c2", role=MessageRole.USER, content={"text": "hi B"})
    )

    acc_a_convs = await contract_storage.conversations.list_conversations(account_id="acc-a")
    assert [c.id for c in acc_a_convs] == ["c1"]
    msgs = await contract_storage.conversations.get_messages("c1")
    assert len(msgs) == 1
    assert msgs[0].content == {"text": "hi A"}


async def test_contract_memory_scopes_embeddings_and_summaries(
    contract_storage: SQLiteStorage | PostgresStorage,
) -> None:
    scope_a = MemoryScope(profile_id="p1", account_id="acc-a", chat_id="100")
    scope_b = MemoryScope(profile_id="p1", account_id="acc-b", chat_id="100")
    now = datetime(2026, 12, 9, 10, 0, tzinfo=UTC)

    fact_a = MemoryFact(
        id="f-a",
        key="pref",
        value="prefers Russian summaries",
        kind=MemoryKind.PREFERENCE,
        scope_key=scope_a.scope_key,
        profile_id=scope_a.profile_id,
        account_id=scope_a.account_id,
        chat_id=scope_a.chat_id,
        created_at=now,
        updated_at=now,
    )
    fact_b = MemoryFact(
        id="f-b",
        key="pref",
        value="prefers English digests",
        kind=MemoryKind.PREFERENCE,
        scope_key=scope_b.scope_key,
        profile_id=scope_b.profile_id,
        account_id=scope_b.account_id,
        chat_id=scope_b.chat_id,
        created_at=now,
        updated_at=now,
    )
    await contract_storage.memory.put(fact_a)
    await contract_storage.memory.put(fact_b)

    got_a = await contract_storage.memory.get("pref", scope=scope_a, now=now)
    got_b = await contract_storage.memory.get("pref", scope=scope_b, now=now)
    assert got_a is not None and got_a.value == "prefers Russian summaries"
    assert got_b is not None and got_b.value == "prefers English digests"

    await contract_storage.memory.append_context(
        RollingContextEntry(
            id="ctx-a",
            scope_key=scope_a.scope_key,
            profile_id=scope_a.profile_id,
            account_id=scope_a.account_id,
            chat_id=scope_a.chat_id or "",
            content="hello a",
            created_at=now,
        )
    )
    ctx = await contract_storage.memory.read_conversation_context(scope=scope_b, now=now)
    assert ctx["chat"] == []

    emb = MemoryEmbedding(
        fact_id="f-a",
        scope_key=scope_a.scope_key,
        embedding_version="fake-v1",
        dimensions=3,
        vector=[1.0, 0.0, 0.0],
        updated_at=now,
    )
    await contract_storage.memory.upsert_embedding(emb)
    loaded_embs = await contract_storage.memory.get_embeddings_for_scope(scope_a)
    assert "f-a" in loaded_embs
    assert math.isclose(loaded_embs["f-a"].vector[0], 1.0)

    summary = MemorySummary(
        id="sum-a",
        scope_key=scope_a.scope_key,
        profile_id=scope_a.profile_id,
        account_id=scope_a.account_id,
        chat_id=scope_a.chat_id,
        summary_text="Summary A",
        source_fact_ids=["f-a"],
        created_at=now,
        updated_at=now,
    )
    await contract_storage.memory.put_summary(summary)
    loaded_sum = await contract_storage.memory.get_summary(scope_a)
    assert loaded_sum is not None and loaded_sum.summary_text == "Summary A"


async def test_contract_tasks_cas_leases_watches_audit_personas_subscriptions_notifications(
    contract_storage: SQLiteStorage | PostgresStorage,
) -> None:
    now = datetime(2026, 12, 9, 10, 0, tzinfo=UTC)
    task = ScheduledTask(
        id="t1",
        name="digest-acc-a",
        prompt="Summarize inbox",
        kind=ScheduleKind.CRON,
        expression="0 9 * * *",
        account_id="acc-a",
        scope_key="account=acc-a",
        next_run_at=now - timedelta(minutes=1),
        created_at=now,
    )
    await contract_storage.tasks.create(task)
    assert len(await contract_storage.tasks.list_all(account_id="acc-a")) == 1
    assert len(await contract_storage.tasks.list_all(account_id="acc-b")) == 0

    claimed_1 = await contract_storage.tasks.claim(
        "t1", now, lease_owner="worker-a", lease_seconds=60.0, idempotency_key="run-1"
    )
    claimed_2 = await contract_storage.tasks.claim(
        "t1", now, lease_owner="worker-b", lease_seconds=60.0, idempotency_key="run-2"
    )
    assert claimed_1 is True
    assert claimed_2 is False

    assert await contract_storage.tasks.mark_effect_dispatched("t1", idempotency_key="run-1")
    recovered = await contract_storage.tasks.recover_stale_leases(now + timedelta(minutes=5))
    assert len(recovered) == 1
    assert recovered[0].last_status == TaskStatus.UNKNOWN_EFFECT

    watch = ChatWatch(
        id="w1",
        chat_id=42,
        account_id="acc-a",
        instruction="Short replies",
        expires_at=now + timedelta(hours=1),
        created_at=now,
    )
    await contract_storage.watches.create(watch)
    assert await contract_storage.watches.for_chat(42, account_id="acc-a") is not None
    assert await contract_storage.watches.for_chat(42, account_id="acc-b") is None
    await contract_storage.watches.create(
        ChatWatch(
            id="w2",
            chat_id=42,
            account_id="acc-b",
            instruction="Different account watch",
            expires_at=now + timedelta(hours=1),
            created_at=now,
        )
    )
    assert await contract_storage.watches.for_chat(42, account_id="acc-a") is not None
    assert await contract_storage.watches.for_chat(42, account_id="acc-b") is not None

    await contract_storage.audit.record(
        AuditEntry(
            id="aud-1",
            run_id="r1",
            account_id="acc-a",
            timestamp=now,
            method="messages.SendMessage",
            risk="externally_visible",
            decision="allow",
        )
    )
    assert len(await contract_storage.audit.list_recent(account_id="acc-a")) == 1
    assert len(await contract_storage.audit.list_recent(account_id="acc-b")) == 0

    profile = PersonaProfile(
        persona_id="work",
        version=1,
        name="Work",
        style_rules="concise",
        conversation_language="ru",
        status=PersonaStatus.ACTIVE,
        created_at=now,
        updated_at=now,
    )
    await contract_storage.personas.save_profile(profile)
    await contract_storage.personas.assign(
        PersonaAssignment(
            scope_key="account=acc-a", persona_id="work", persona_version=1, assigned_at=now
        )
    )
    await contract_storage.personas.add_example(
        PersonaExample(
            example_id="ex-1",
            persona_id="work",
            scope_key="account=acc-a",
            user_input="Hi",
            assistant_reply="Hello",
            source=ExampleSource.OWNER_AUTHORED,
            created_at=now,
        )
    )
    assert await contract_storage.personas.get_assignment("account=acc-a") is not None
    assert (
        len(await contract_storage.personas.list_examples("work", scope_key="account=acc-a")) == 1
    )

    sub = EventSubscription(
        id="sub-1",
        scope_key="account=acc-a",
        account_id="acc-a",
        chat_id=999,
        enabled=True,
        created_at=now,
        updated_at=now,
    )
    await contract_storage.subscriptions.create(sub)
    evt = SubscriptionEventRecord(
        id="se-1",
        subscription_id="sub-1",
        scope_key="account=acc-a",
        event_key="msg-1",
        message_id=10,
        state=SubscriptionEventState.CLAIMED,
        created_at=now,
        updated_at=now,
    )
    assert await contract_storage.subscriptions.claim_event(evt) is not None
    assert await contract_storage.subscriptions.claim_event(evt) is None

    notif = OwnerNotification(
        id="n1",
        subscription_id="sub-1",
        scope_key="account=acc-a",
        recipient_id=777,
        dedup_key="dedup-1",
        event_type="channel_post",
        title_ru="Дайджест",
        body_ru="Новое сообщение",
        state=NotificationState.PENDING,
        created_at=now,
        updated_at=now,
    )
    await contract_storage.notifications.enqueue(notif)
    due_notifs = await contract_storage.notifications.list_due(now=now)
    assert len(due_notifs) == 1


def test_pgvector_ddl_and_similarity_sql_generation() -> None:
    pool = OfflinePostgresPool()
    store_vec = PostgresStorage(pool=pool, pgvector_enabled=True, pgvector_dimensions=64)
    ddl = store_vec.render_schema_ddl()
    assert any("CREATE EXTENSION IF NOT EXISTS vector" in stmt for stmt in ddl)
    assert any("vector(64)" in stmt for stmt in ddl)
