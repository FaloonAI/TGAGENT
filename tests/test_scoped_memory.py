"""Tests for B08: Scoped memory v1, legacy quarantine, consent gating, and R02 rolling context."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from tgagent.config.settings import Settings
from tgagent.security.backup import create_encrypted_backup, restore_encrypted_backup
from tgagent.security.consent import ConsentRecord, InMemoryConsentStore, Scope
from tgagent.storage.migrations import SCHEMA_VERSION
from tgagent.storage.models import MemoryFact, MemoryKind, MemoryScope, RollingContextEntry
from tgagent.storage.sqlite import SQLiteStorage
from tgagent.tools.base import ToolContext
from tgagent.tools.memory_tools import MemoryDeleteTool, MemoryReadTool, MemoryWriteTool


def _create_legacy_v3_db(path: Path) -> None:
    """Create a realistic V3 SQLite database with unscoped legacy memory facts."""
    conn = sqlite3.connect(path)
    try:
        conn.executescript(
            """
            PRAGMA user_version = 3;
            CREATE TABLE conversations (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                metadata TEXT NOT NULL DEFAULT '{}'
            );
            CREATE TABLE messages (
                id TEXT PRIMARY KEY,
                conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at TEXT NOT NULL,
                token_estimate INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE memory_facts (
                id TEXT PRIMARY KEY,
                key TEXT NOT NULL UNIQUE,
                value TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'general',
                source TEXT NOT NULL DEFAULT 'agent',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE scheduled_tasks (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL UNIQUE,
                prompt TEXT NOT NULL,
                kind TEXT NOT NULL,
                expression TEXT NOT NULL,
                timezone TEXT NOT NULL DEFAULT 'UTC',
                enabled INTEGER NOT NULL DEFAULT 1,
                next_run_at TEXT,
                last_run_at TEXT,
                last_status TEXT,
                last_error TEXT,
                run_count INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                metadata TEXT NOT NULL DEFAULT '{}'
            );
            CREATE TABLE audit_log (
                id TEXT PRIMARY KEY,
                run_id TEXT NOT NULL,
                conversation_id TEXT,
                timestamp TEXT NOT NULL,
                method TEXT NOT NULL,
                risk TEXT NOT NULL,
                decision TEXT NOT NULL,
                target TEXT,
                argument_digest TEXT NOT NULL DEFAULT '',
                argument_preview TEXT,
                succeeded INTEGER NOT NULL DEFAULT 1,
                error TEXT,
                duration_ms REAL NOT NULL DEFAULT 0,
                origin TEXT NOT NULL DEFAULT 'tool',
                suspicion REAL NOT NULL DEFAULT 0
            );
            CREATE TABLE chat_watches (
                id TEXT PRIMARY KEY,
                chat_id INTEGER NOT NULL UNIQUE,
                chat_title TEXT NOT NULL DEFAULT '',
                instruction TEXT NOT NULL,
                senders TEXT NOT NULL DEFAULT '[]',
                enabled INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                expires_at TEXT,
                max_replies INTEGER NOT NULL DEFAULT 20,
                reply_count INTEGER NOT NULL DEFAULT 0,
                last_reply_at TEXT,
                stopped_because TEXT,
                metadata TEXT NOT NULL DEFAULT '{}'
            );
            """
        )
        now = datetime(2026, 1, 1, tzinfo=UTC).isoformat()
        conn.execute(
            "INSERT INTO memory_facts (id, key, value, category, source, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("legacy-1", "user.timezone", "Europe/Moscow", "preference", "agent", now, now),
        )
        conn.commit()
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_legacy_v3_upgrade_quarantines_unscoped_facts_and_allows_assignment(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "legacy.db"
    _create_legacy_v3_db(db_path)

    async with SQLiteStorage(db_path) as storage:
        # Schema version bumped to >= 4 and idempotent on second open
        assert SCHEMA_VERSION >= 4
        # Unscoped legacy fact is quarantined, never leaked into default or chat scopes
        assert await storage.memory.get("user.timezone") is None
        assert await storage.memory.search("Moscow") == []
        quarantined = await storage.memory.list_quarantined()
        assert [f.id for f in quarantined] == ["legacy-1"]
        assert quarantined[0].quarantined is True

        # Owner assigns legacy fact to an explicit scope
        target_scope = MemoryScope(account_id="acc1", chat_id="100", participant_id="u1")
        assigned = await storage.memory.assign_scope("legacy-1", target_scope, consent_ref="c-1")
        assert assigned is not None
        assert assigned.quarantined is False
        assert await storage.memory.get("user.timezone", scope=target_scope) is not None
        assert (
            await storage.memory.get("user.timezone", scope=MemoryScope(account_id="acc2")) is None
        )

    # Re-opening migrated DB must be idempotent
    async with SQLiteStorage(db_path) as storage2:
        target_scope = MemoryScope(account_id="acc1", chat_id="100", participant_id="u1")
        fact = await storage2.memory.get("user.timezone", scope=target_scope)
        assert fact is not None
        assert fact.value == "Europe/Moscow"


@pytest.mark.asyncio
async def test_backup_and_restore_preserves_scoped_memory(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    db_path = data_dir / "tgagent.db"
    scope = MemoryScope(account_id="acc1", chat_id="42")

    async with SQLiteStorage(db_path) as storage:
        await storage.memory.put(
            MemoryFact(
                key="team.channel",
                value="@dev",
                scope_key=scope.scope_key,
                account_id=scope.account_id,
                chat_id=scope.chat_id,
                kind=MemoryKind.FACT,
                provenance_ref="msg:10",
            )
        )

    backup_file = tmp_path / "backup.tgbackup"
    restore_dir = tmp_path / "restored"
    master_key = b"0123456789abcdef0123456789abcdef"
    create_encrypted_backup(
        output_path=backup_file,
        master_key=master_key,
        database_path=db_path,
    )
    restore_encrypted_backup(
        backup_file,
        target_data_dir=restore_dir,
        master_key=master_key,
    )

    async with SQLiteStorage(restore_dir / "tgagent.db") as restored:
        fact = await restored.memory.get("team.channel", scope=scope)
        assert fact is not None
        assert fact.value == "@dev"
        assert fact.provenance_ref == "msg:10"


@pytest.mark.asyncio
async def test_cross_account_chat_participant_isolation_and_ttl(tmp_path: Path) -> None:
    db_path = tmp_path / "iso.db"
    now = datetime(2026, 5, 1, 12, 0, tzinfo=UTC)
    s_a1_c1_u1 = MemoryScope(account_id="acc1", chat_id="100", participant_id="u1")
    s_a1_c1_u2 = MemoryScope(account_id="acc1", chat_id="100", participant_id="u2")
    s_a2_c1_u1 = MemoryScope(account_id="acc2", chat_id="100", participant_id="u1")

    async with SQLiteStorage(db_path) as storage:
        await storage.memory.put(
            MemoryFact(
                key="secret.note",
                value="u1-acc1",
                scope_key=s_a1_c1_u1.scope_key,
                account_id=s_a1_c1_u1.account_id,
                chat_id=s_a1_c1_u1.chat_id,
                participant_id=s_a1_c1_u1.participant_id,
                expires_at=now + timedelta(minutes=10),
            )
        )
        await storage.memory.put(
            MemoryFact(
                key="secret.note",
                value="u2-acc1",
                scope_key=s_a1_c1_u2.scope_key,
                account_id=s_a1_c1_u2.account_id,
                chat_id=s_a1_c1_u2.chat_id,
                participant_id=s_a1_c1_u2.participant_id,
            )
        )

        f1 = await storage.memory.get("secret.note", scope=s_a1_c1_u1, now=now)
        f2 = await storage.memory.get("secret.note", scope=s_a1_c1_u2, now=now)
        f3 = await storage.memory.get("secret.note", scope=s_a2_c1_u1, now=now)
        assert f1 is not None and f1.value == "u1-acc1"
        assert f2 is not None and f2.value == "u2-acc1"
        assert f3 is None

        # After TTL expires, fact is not returned
        expired_now = now + timedelta(minutes=11)
        assert await storage.memory.get("secret.note", scope=s_a1_c1_u1, now=expired_now) is None
        assert await storage.memory.search("u1-acc1", scope=s_a1_c1_u1, now=expired_now) == []


@pytest.mark.asyncio
async def test_revoked_consent_blocks_retrieval_and_deletion_cascades(tmp_path: Path) -> None:
    db_path = tmp_path / "consent.db"
    now = datetime(2026, 5, 1, 12, 0, tzinfo=UTC)
    consent_store = InMemoryConsentStore()
    consent_store.grant(
        ConsentRecord(
            consent_id="c-chat-7",
            scope=Scope(account_id="acc1", chat_id="7", actor_id="u1", purpose="memory"),
            subject="u1",
            purposes=frozenset({"memory"}),
            granted_at=now,
        )
    )
    mem_scope = MemoryScope(account_id="acc1", chat_id="7", participant_id="u1")

    async with SQLiteStorage(db_path) as storage:
        await storage.memory.put(
            MemoryFact(
                key="pref.lang",
                value="ru",
                scope_key=mem_scope.scope_key,
                account_id="acc1",
                chat_id="7",
                participant_id="u1",
                consent_ref="c-chat-7",
            )
        )
        await storage.memory.append_context(
            RollingContextEntry(
                scope_key=mem_scope.scope_key,
                account_id="acc1",
                chat_id="7",
                participant_id="u1",
                dedup_key="m1",
                content="hello",
                consent_ref="c-chat-7",
                created_at=now,
            ),
            max_entries=5,
        )

        assert (
            await storage.memory.get(
                "pref.lang", scope=mem_scope, now=now, consent_store=consent_store
            )
            is not None
        )

        # Revoke consent -> retrieval blocked for both facts and rolling context
        consent_store.revoke("c-chat-7", revoked_at=now + timedelta(seconds=5))
        later = now + timedelta(seconds=10)
        assert (
            await storage.memory.get(
                "pref.lang", scope=mem_scope, now=later, consent_store=consent_store
            )
            is None
        )
        ctx = await storage.memory.read_conversation_context(
            scope=mem_scope, now=later, consent_store=consent_store
        )
        assert ctx["chat"] == [] and ctx["participant"] == []

        # Deletion cascades both facts and derived context records
        removed = await storage.memory.delete_by_scope(mem_scope)
        assert removed >= 2
        ctx_after = await storage.memory.read_conversation_context(scope=mem_scope, now=later)
        assert ctx_after["chat"] == [] and ctx_after["participant"] == []


@pytest.mark.asyncio
async def test_rolling_context_r02_bounded_dedup_and_deterministic_order(tmp_path: Path) -> None:
    db_path = tmp_path / "r02.db"
    base = datetime(2026, 5, 1, 12, 0, tzinfo=UTC)
    chat_scope = MemoryScope(account_id="acc1", chat_id="50")
    part_scope = MemoryScope(account_id="acc1", chat_id="50", participant_id="u9")

    async with SQLiteStorage(db_path) as storage:
        # Insert 4 chat entries with max_entries=3 and a duplicate dedup_key="k2"
        for idx, (dkey, text) in enumerate(
            [
                ("k1", "first"),
                ("k2", "second-v1"),
                ("k2", "second-v2"),
                ("k3", "third"),
                ("k4", "fourth"),
            ]
        ):
            await storage.memory.append_context(
                RollingContextEntry(
                    scope_key=chat_scope.scope_key,
                    account_id="acc1",
                    chat_id="50",
                    participant_id=None,
                    dedup_key=dkey,
                    content=text,
                    created_at=base + timedelta(seconds=idx),
                    expires_at=base + timedelta(minutes=30),
                ),
                max_entries=3,
            )

        await storage.memory.append_context(
            RollingContextEntry(
                scope_key=part_scope.scope_key,
                account_id="acc1",
                chat_id="50",
                participant_id="u9",
                dedup_key="p1",
                content="participant-only",
                created_at=base + timedelta(seconds=10),
            ),
            max_entries=2,
        )

        ctx = await storage.memory.read_conversation_context(
            scope=part_scope,
            max_chat_entries=3,
            max_participant_entries=2,
            now=base + timedelta(minutes=1),
        )
        assert [e.content for e in ctx["chat"]] == ["second-v2", "third", "fourth"]
        assert [e.content for e in ctx["participant"]] == ["participant-only"]


@pytest.mark.asyncio
async def test_memory_tools_respect_scope_and_keep_untrusted_read(tmp_path: Path) -> None:
    db_path = tmp_path / "tools.db"
    settings = Settings()
    scope_a = MemoryScope(account_id="acc1", chat_id="11")
    scope_b = MemoryScope(account_id="acc1", chat_id="22")

    async with SQLiteStorage(db_path) as storage:
        ctx_a = ToolContext(run_id="r1", settings=settings, memory=storage.memory, scope=scope_a)
        ctx_b = ToolContext(run_id="r2", settings=settings, memory=storage.memory, scope=scope_b)

        write_res = await MemoryWriteTool().run(
            {"key": "topic", "value": "alpha", "provenance_ref": "msg:1"},
            ctx_a,
        )
        assert not write_res.is_error

        read_a = await MemoryReadTool().run({"key": "topic"}, ctx_a)
        read_b = await MemoryReadTool().run({"key": "topic"}, ctx_b)
        assert json.loads(read_a.content)["count"] == 1
        assert json.loads(read_b.content)["count"] == 0

        del_res = await MemoryDeleteTool().run({"key": "topic"}, ctx_a)
        assert json.loads(del_res.content)["deleted"] is True
