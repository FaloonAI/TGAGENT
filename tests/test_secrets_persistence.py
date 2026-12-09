"""B04 regression tests: secrets encryption, key management, backups, migration, and redaction."""

from __future__ import annotations

import base64
import importlib.util
import os
import sqlite3
import stat
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from tgagent.config.settings import Settings, load_settings
from tgagent.errors import CryptoError
from tgagent.interfaces.cli import app
from tgagent.observability.redaction import (
    PLACEHOLDER,
    SecretRegistry,
    format_redacted_exception,
    redact_argv,
)
from tgagent.security.backup import create_encrypted_backup, restore_encrypted_backup
from tgagent.security.crypto import (
    ENVELOPE_MAGIC,
    KeyDomain,
    decrypt_bytes,
    derive_domain_keys,
    derive_key_from_passphrase,
    encrypt_bytes,
)
from tgagent.security.keystore import MasterKeyStore, rotate_master_key
from tgagent.security.session_vault import (
    export_encrypted_session_env,
    migrate_session_to_encrypted,
    rollback_session_migration,
)
from tgagent.storage.sqlite import SQLiteStorage

SQLITE_MAGIC = b"SQLite format 3\x00"


def _make_synthetic_sqlite(path: Path, table_value: str = "synthetic-session-token") -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS sessions (id INTEGER PRIMARY KEY, auth TEXT)")
        conn.execute("INSERT INTO sessions (auth) VALUES (?)", (table_value,))
        conn.commit()
    finally:
        conn.close()
    raw = path.read_bytes()
    assert raw.startswith(SQLITE_MAGIC)
    return raw


def _load_entrypoint() -> Any:
    entrypoint_path = Path(__file__).resolve().parents[1] / "docker" / "entrypoint.py"
    spec = importlib.util.spec_from_file_location("tgagent_docker_entrypoint", entrypoint_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestAuthenticatedEnvelopeAndKeySeparation:
    def test_domain_keys_are_distinct(self) -> None:
        master = os.urandom(32)
        salt = os.urandom(16)
        sess_enc, sess_mac = derive_domain_keys(master, domain=KeyDomain.SESSION, salt=salt)
        bkp_enc, bkp_mac = derive_domain_keys(master, domain=KeyDomain.BACKUP, salt=salt)
        stg_enc, stg_mac = derive_domain_keys(master, domain=KeyDomain.STORAGE, salt=salt)

        assert len({sess_enc, bkp_enc, stg_enc}) == 3
        assert len({sess_mac, bkp_mac, stg_mac}) == 3

    def test_encrypt_decrypt_roundtrip_and_domain_isolation(self) -> None:
        master = os.urandom(32)
        payload = b"SQLite format 3\x00synthetic-auth-key-material"
        envelope = encrypt_bytes(payload, master_key=master, domain=KeyDomain.SESSION)

        assert envelope.startswith(ENVELOPE_MAGIC)
        assert b"synthetic-auth-key-material" not in envelope
        assert decrypt_bytes(envelope, master_key=master, domain=KeyDomain.SESSION) == payload

        # Cross-domain decrypt must fail closed.
        with pytest.raises(CryptoError):
            decrypt_bytes(envelope, master_key=master, domain=KeyDomain.BACKUP)

    def test_missing_wrong_key_or_tamper_fails_closed(self) -> None:
        master = os.urandom(32)
        wrong = os.urandom(32)
        envelope = encrypt_bytes(b"secret-payload", master_key=master, domain=KeyDomain.BACKUP)

        with pytest.raises(CryptoError):
            decrypt_bytes(envelope, master_key=b"", domain=KeyDomain.BACKUP)

        with pytest.raises(CryptoError):
            decrypt_bytes(envelope, master_key=wrong, domain=KeyDomain.BACKUP)

        tampered = bytearray(envelope)
        tampered[-1] ^= 0xFF
        with pytest.raises(CryptoError):
            decrypt_bytes(bytes(tampered), master_key=master, domain=KeyDomain.BACKUP)

    def test_passphrase_kdf_roundtrip_and_wrong_passphrase(self) -> None:
        salt = os.urandom(16)
        key = derive_key_from_passphrase("correct-horse-battery-staple", salt)
        wrong = derive_key_from_passphrase("wrong-passphrase", salt)
        assert len(key) == 32
        assert key != wrong


class TestMasterKeyStoreAndRotation:
    def test_generate_and_load_master_key_file(self, tmp_path: Path) -> None:
        key_file = tmp_path / "keys" / "master.key"
        store = MasterKeyStore(key_file=key_file)
        generated = store.get_or_create_key()
        assert len(generated) == 32
        assert key_file.exists()

        reloaded = MasterKeyStore(key_file=key_file).load_key()
        assert reloaded == generated

        if os.name != "nt":
            assert stat.S_IMODE(key_file.stat().st_mode) == 0o600
            assert stat.S_IMODE(key_file.parent.stat().st_mode) == 0o700

    @pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits only")
    def test_permissive_key_file_fails_closed_on_posix(self, tmp_path: Path) -> None:
        key_file = tmp_path / "master.key"
        key_file.write_text(
            base64.urlsafe_b64encode(os.urandom(32)).decode("ascii"), encoding="utf-8"
        )
        key_file.chmod(0o644)

        store = MasterKeyStore(key_file=key_file)
        with pytest.raises(CryptoError):
            store.load_key()

    def test_rotate_master_key_reencrypts_session_and_creates_recovery(
        self, tmp_path: Path
    ) -> None:
        session_path = tmp_path / "sessions" / "tgagent.session"
        raw = _make_synthetic_sqlite(session_path)
        old_key = os.urandom(32)
        vault_path = session_path.with_suffix(".session.enc")
        vault_path.write_bytes(encrypt_bytes(raw, master_key=old_key, domain=KeyDomain.SESSION))
        session_path.unlink()

        key_file = tmp_path / "keys" / "master.key"
        MasterKeyStore(key_file=key_file).save_key(old_key)
        recovery_path = tmp_path / "keys" / "recovery.enc"

        result = rotate_master_key(
            key_store=MasterKeyStore(key_file=key_file),
            vault_paths=[vault_path],
            recovery_passphrase="recovery-passphrase-123",
            recovery_output=recovery_path,
        )

        assert result.new_key != old_key
        assert recovery_path.exists()
        # Old key must no longer decrypt the rotated vault.
        with pytest.raises(CryptoError):
            decrypt_bytes(vault_path.read_bytes(), master_key=old_key, domain=KeyDomain.SESSION)
        # New key decrypts cleanly.
        assert (
            decrypt_bytes(
                vault_path.read_bytes(), master_key=result.new_key, domain=KeyDomain.SESSION
            )
            == raw
        )


class TestSessionMigrationRollbackAndBackupRestore:
    def test_migrate_and_rollback_synthetic_session_with_wal(self, tmp_path: Path) -> None:
        session_path = tmp_path / "sessions" / "tgagent.session"
        raw = _make_synthetic_sqlite(session_path, "synt-auth-1")
        wal_path = Path(f"{session_path}-wal")
        shm_path = Path(f"{session_path}-shm")
        wal_path.write_bytes(b"stale-wal-bytes")
        shm_path.write_bytes(b"stale-shm-bytes")

        master_key = os.urandom(32)
        migration = migrate_session_to_encrypted(
            session_path=session_path,
            master_key=master_key,
            remove_plaintext=True,
        )

        assert migration.vault_path.exists()
        assert not session_path.exists()
        assert not wal_path.exists()
        assert not shm_path.exists()
        assert migration.rollback_path.exists()
        assert (
            decrypt_bytes(
                migration.vault_path.read_bytes(), master_key=master_key, domain=KeyDomain.SESSION
            )
            == raw
        )

        # Rollback restores the original plaintext session.
        rollback_session_migration(
            vault_path=migration.vault_path,
            rollback_path=migration.rollback_path,
            session_path=session_path,
            master_key=master_key,
        )
        assert session_path.exists()
        assert session_path.read_bytes() == raw

    def test_encrypted_backup_and_restore_covers_db_wal_session_metadata_and_downloads(
        self, tmp_path: Path
    ) -> None:
        data_dir = tmp_path / "data"
        settings = load_settings(data_dir=data_dir)
        settings.ensure_directories()

        raw_session = _make_synthetic_sqlite(settings.session_path, "session-secret")
        db_path = settings.storage.database_path
        assert db_path is not None
        _make_synthetic_sqlite(db_path, "db-secret")
        wal_path = Path(f"{db_path}-wal")
        wal_path.write_bytes(b"wal-uncheckpointed-data")
        dl_file = settings.media.download_dir / "sample.txt"  # type: ignore[operator]
        dl_file.write_text("private downloaded payload", encoding="utf-8")
        meta_file = settings.data_dir / "metadata.json"
        meta_file.write_text('{"profile": "synthetic"}', encoding="utf-8")

        master_key = os.urandom(32)
        backup_file = tmp_path / "tgagent-backup.enc"
        create_encrypted_backup(
            output_path=backup_file,
            master_key=master_key,
            session_path=settings.session_path,
            database_path=db_path,
            downloads_dir=settings.media.download_dir,
            metadata_paths=[meta_file],
        )

        blob = backup_file.read_bytes()
        assert blob.startswith(ENVELOPE_MAGIC)
        assert b"private downloaded payload" not in blob
        assert b"session-secret" not in blob

        # Wipe target directory and verify wrong/missing key fails closed.
        restore_dir = tmp_path / "restored"
        with pytest.raises(CryptoError):
            restore_encrypted_backup(
                backup_file, target_data_dir=restore_dir, master_key=os.urandom(32)
            )
        with pytest.raises(CryptoError):
            restore_encrypted_backup(backup_file, target_data_dir=restore_dir, master_key=b"")

        # Valid key restores everything cleanly.
        manifest = restore_encrypted_backup(
            backup_file, target_data_dir=restore_dir, master_key=master_key
        )
        assert "sessions/tgagent.session" in manifest.files
        assert (restore_dir / "sessions" / "tgagent.session").read_bytes() == raw_session
        assert (restore_dir / "media" / "sample.txt").read_text(
            encoding="utf-8"
        ) == "private downloaded payload"
        assert (restore_dir / "metadata.json").read_text(
            encoding="utf-8"
        ) == '{"profile": "synthetic"}'

    def test_backup_includes_encrypted_session_vault_when_plaintext_removed(
        self, tmp_path: Path
    ) -> None:
        settings = Settings(data_dir=tmp_path / "data")
        settings.ensure_directories()
        _make_synthetic_sqlite(settings.session_path, "vault-secret")
        master_key = os.urandom(32)
        migrate_session_to_encrypted(
            session_path=settings.session_path,
            master_key=master_key,
            remove_plaintext=True,
        )
        assert not settings.session_path.exists()

        backup_file = tmp_path / "vault-backup.enc"
        create_encrypted_backup(
            output_path=backup_file,
            master_key=master_key,
            session_path=settings.session_path,
        )

        restore_dir = tmp_path / "restored"
        manifest = restore_encrypted_backup(
            backup_file, target_data_dir=restore_dir, master_key=master_key
        )
        assert "sessions/tgagent.session.enc" in manifest.files
        restored_enc = restore_dir / "sessions" / "tgagent.session.enc"
        assert restored_enc.exists()
        assert decrypt_bytes(
            restored_enc.read_bytes(), master_key=master_key, domain=KeyDomain.SESSION
        ).startswith(b"SQLite format 3\x00")


class TestDockerEntrypointEncryptedSession:
    def test_entrypoint_installs_encrypted_session_and_fails_closed_on_wrong_key(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        ep = _load_entrypoint()
        session_dir = tmp_path / "sessions"
        raw_sqlite = _make_synthetic_sqlite(tmp_path / "src.session")
        master_key = os.urandom(32)
        enc_b64 = export_encrypted_session_env(raw_sqlite, master_key=master_key)

        # Wrong key must fail closed.
        monkeypatch.setenv("TGAGENT_SESSION_ENC", enc_b64)
        monkeypatch.setenv(
            "TGAGENT_MASTER_KEY", base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")
        )
        monkeypatch.delenv("TGAGENT_SESSION_B64", raising=False)
        with pytest.raises(SystemExit) as exc:
            ep.install_session(session_dir)
        assert exc.value.code == 1
        assert not (session_dir / "tgagent.session").exists()

        # Valid key installs the session.
        monkeypatch.setenv(
            "TGAGENT_MASTER_KEY", base64.urlsafe_b64encode(master_key).decode("ascii")
        )
        ep.install_session(session_dir)
        installed = session_dir / "tgagent.session"
        assert installed.exists()
        assert installed.read_bytes() == raw_sqlite
        captured = capsys.readouterr()
        assert enc_b64 not in captured.err

    def test_entrypoint_legacy_b64_warns_and_can_be_disabled(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        ep = _load_entrypoint()
        session_dir = tmp_path / "sessions"
        raw_sqlite = _make_synthetic_sqlite(tmp_path / "src.session")
        b64 = base64.b64encode(raw_sqlite).decode("ascii")

        monkeypatch.delenv("TGAGENT_SESSION_ENC", raising=False)
        monkeypatch.setenv("TGAGENT_SESSION_B64", b64)
        monkeypatch.setenv("TGAGENT_ALLOW_LEGACY_SESSION_B64", "0")
        with pytest.raises(SystemExit) as exc:
            ep.install_session(session_dir)
        assert exc.value.code == 1

        monkeypatch.setenv("TGAGENT_ALLOW_LEGACY_SESSION_B64", "1")
        ep.install_session(session_dir)
        assert (session_dir / "tgagent.session").exists()
        assert "deprecated" in capsys.readouterr().err.lower()


class TestStorageAndRedactionHardening:
    @pytest.mark.asyncio
    async def test_sqlite_close_checkpoints_wal(self, tmp_path: Path) -> None:
        db_path = tmp_path / "db" / "tgagent.db"
        storage = SQLiteStorage(db_path)
        await storage.connect()
        await storage.execute("CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT)")
        await storage.execute("INSERT INTO kv (k, v) VALUES ('a', '1')")
        await storage.close()

        wal_path = Path(f"{db_path}-wal")
        assert not wal_path.exists() or wal_path.stat().st_size == 0

    def test_redact_argv_and_crash_output(self) -> None:
        reg = SecretRegistry()
        reg.register("super-secret-master-key-value")

        argv = [
            "tgagent",
            "backup",
            "--master-key",
            "super-secret-master-key-value",
            "--token=123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZ123456789",
        ]
        safe_argv = redact_argv(argv, registry=reg)
        joined = " ".join(safe_argv)
        assert "super-secret-master-key-value" not in joined
        assert "ABCDEFGHIJKLMNOPQRSTUVWXYZ" not in joined
        assert PLACEHOLDER in joined

        try:
            raise RuntimeError(
                "Crash with super-secret-master-key-value and sk-ant-1234567890abcdef1234"
            )
        except RuntimeError as exc:
            tb = format_redacted_exception(type(exc), exc, exc.__traceback__, registry=reg)
        assert "super-secret-master-key-value" not in tb
        assert "sk-ant-1234567890abcdef1234" not in tb
        assert PLACEHOLDER in tb

    def test_cli_security_backup_rejects_secret_flags_in_argv(self) -> None:
        runner = CliRunner()
        res = runner.invoke(app, ["backup", "--master-key", "should-never-be-accepted"])
        assert res.exit_code != 0
        assert "should-never-be-accepted" not in res.output
