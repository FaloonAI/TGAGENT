"""TDD tests for cross-backend storage export, import, encrypted backup, and rollback."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest

from tests.test_storage_contracts import OfflinePostgresPool
from tgagent.errors import CryptoError, StorageError
from tgagent.persona.models import PersonaProfile, PersonaStatus
from tgagent.storage.models import (
    AuditEntry,
    Conversation,
    MemoryFact,
    MemoryKind,
    MemoryScope,
    MessageRole,
    ScheduledTask,
    ScheduleKind,
    StoredMessage,
)
from tgagent.storage.portability import (
    export_storage_snapshot,
    import_storage_snapshot,
    read_snapshot_file,
    rollback_storage_import,
    write_snapshot_file,
)
from tgagent.storage.postgres import PostgresStorage
from tgagent.storage.sqlite import SQLiteStorage


async def _seed_storage(store: SQLiteStorage | PostgresStorage) -> None:
    now = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
    await store.conversations.create_conversation(
        Conversation(
            id="conv-1", title="Seeded", account_id="acc-a", created_at=now, updated_at=now
        )
    )
    await store.conversations.add_message(
        StoredMessage(
            id="msg-1",
            conversation_id="conv-1",
            role=MessageRole.USER,
            content={"text": "hello portability"},
            created_at=now,
        )
    )
    scope_a = MemoryScope(account_id="acc-a")
    await store.memory.put(
        MemoryFact(
            id="fact-1",
            key="timezone",
            value="UTC+7",
            kind=MemoryKind.FACT,
            scope_key=scope_a.scope_key,
            profile_id=scope_a.profile_id,
            account_id=scope_a.account_id,
            created_at=now,
            updated_at=now,
        )
    )
    await store.tasks.create(
        ScheduledTask(
            id="task-1",
            name="daily-report",
            prompt="Report status",
            kind=ScheduleKind.CRON,
            expression="0 8 * * *",
            account_id="acc-a",
            scope_key="account=acc-a",
            created_at=now,
        )
    )
    await store.audit.record(
        AuditEntry(
            id="aud-1",
            run_id="run-1",
            account_id="acc-a",
            timestamp=now,
            method="messages.GetDialogs",
            risk="read_only",
            decision="allow",
        )
    )
    await store.personas.save_profile(
        PersonaProfile(
            persona_id="default-ru",
            version=1,
            name="Деловой",
            style_rules="краткий",
            conversation_language="ru",
            status=PersonaStatus.ACTIVE,
            created_at=now,
            updated_at=now,
        )
    )


async def test_sqlite_to_postgres_and_back_roundtrip_with_encrypted_snapshot(
    tmp_path: Path,
) -> None:
    sqlite_src = SQLiteStorage(tmp_path / "source.db")
    await sqlite_src.connect()
    await _seed_storage(sqlite_src)

    snap = await export_storage_snapshot(sqlite_src, source_backend="sqlite")
    assert snap.checksum_sha256
    assert len(snap.conversations) == 1
    assert len(snap.memory_facts) == 1

    master_key = os.urandom(32)
    snap_path = tmp_path / "export.tgenc"
    write_snapshot_file(snap, snap_path, master_key=master_key)

    with pytest.raises(CryptoError):
        read_snapshot_file(snap_path, master_key=os.urandom(32))

    loaded_snap = read_snapshot_file(snap_path, master_key=master_key)

    pg_target = PostgresStorage(pool=OfflinePostgresPool())
    await pg_target.connect()
    rollback_dir = tmp_path / "rollback"
    res = await import_storage_snapshot(
        pg_target,
        loaded_snap,
        rollback_dir=rollback_dir,
        master_key=master_key,
    )
    assert res.rollback_path is not None and res.rollback_path.exists()
    assert res.imported_counts["conversations"] == 1
    assert res.imported_counts["tasks"] == 1

    pg_conv = await pg_target.conversations.get_conversation("conv-1")
    assert pg_conv is not None and pg_conv.account_id == "acc-a"

    roundtrip_snap = await export_storage_snapshot(pg_target, source_backend="postgres")
    sqlite_dst = SQLiteStorage(tmp_path / "dest.db")
    await sqlite_dst.connect()
    await import_storage_snapshot(sqlite_dst, roundtrip_snap)
    fact = await sqlite_dst.memory.get("timezone", scope=MemoryScope(account_id="acc-a"))
    assert fact is not None and fact.value == "UTC+7"

    await sqlite_src.close()
    await pg_target.close()
    await sqlite_dst.close()


async def test_tampered_snapshot_rejected_and_import_rollback_restores_prior_state(
    tmp_path: Path,
) -> None:
    store = SQLiteStorage(tmp_path / "target.db")
    await store.connect()
    await store.conversations.create_conversation(
        Conversation(id="orig-conv", title="Original", account_id="default")
    )

    plain_path = tmp_path / "tampered.json"
    snap = await export_storage_snapshot(store, source_backend="sqlite")
    write_snapshot_file(snap, plain_path)
    raw = json.loads(plain_path.read_text(encoding="utf-8"))
    raw["conversations"][0]["title"] = "Tampered"
    plain_path.write_text(json.dumps(raw), encoding="utf-8")

    with pytest.raises(StorageError, match="checksum"):
        read_snapshot_file(plain_path)

    bad_snap = snap.model_copy(update={"schema_version": 999})
    rollback_dir = tmp_path / "rb"
    with pytest.raises(StorageError, match="schema_version"):
        await import_storage_snapshot(store, bad_snap, rollback_dir=rollback_dir)

    rb_files = list(rollback_dir.glob("*.json"))
    assert len(rb_files) == 1
    # Mutate store, then explicitly roll back from pre-import snapshot.
    await store.conversations.delete_conversation("orig-conv")
    assert await store.conversations.get_conversation("orig-conv") is None
    await rollback_storage_import(store, rb_files[0])
    restored = await store.conversations.get_conversation("orig-conv")
    assert restored is not None and restored.title == "Original"
    await store.close()
