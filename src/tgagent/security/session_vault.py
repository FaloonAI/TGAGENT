"""Encrypted Telethon session vault, migration, rollback, and Docker export (ADR-0005)."""

from __future__ import annotations

import base64
import binascii
import contextlib
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from tgagent.errors import CryptoError
from tgagent.security.crypto import (
    KeyDomain,
    decrypt_bytes,
    encrypt_bytes,
    write_private_file,
)

SQLITE_MAGIC: Final = b"SQLite format 3\x00"


@dataclass(frozen=True, slots=True)
class SessionMigrationResult:
    """Artifacts produced by migrating a plaintext SQLite session to an encrypted vault."""

    vault_path: Path
    rollback_path: Path
    removed_sidecars: tuple[Path, ...]


def _checkpoint_and_clean_sidecars(db_path: Path) -> tuple[Path, ...]:
    """Checkpoint any WAL tail into *db_path* and remove SQLite sidecar files."""
    if db_path.exists():
        with contextlib.suppress(sqlite3.Error):
            conn = sqlite3.connect(db_path)
            try:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            finally:
                conn.close()

    removed: list[Path] = []
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = Path(f"{db_path}{suffix}")
        if sidecar.exists():
            sidecar.unlink()
            removed.append(sidecar)
    return tuple(removed)


def migrate_session_to_encrypted(
    *,
    session_path: Path,
    master_key: bytes,
    vault_path: Path | None = None,
    rollback_path: Path | None = None,
    remove_plaintext: bool = True,
) -> SessionMigrationResult:
    """Encrypt a plaintext Telethon SQLite session into a ``.session.enc`` vault."""
    if not session_path.exists():
        raise CryptoError(f"Plaintext session file not found: {session_path}")

    removed_sidecars = _checkpoint_and_clean_sidecars(session_path)
    raw = session_path.read_bytes()
    if not raw.startswith(SQLITE_MAGIC):
        raise CryptoError(f"Session file {session_path} is not a valid SQLite database.")

    target_vault = vault_path or session_path.with_suffix(".session.enc")
    target_rollback = rollback_path or session_path.with_suffix(".session.rollback.enc")

    encrypted = encrypt_bytes(raw, master_key=master_key, domain=KeyDomain.SESSION)
    if decrypt_bytes(encrypted, master_key=master_key, domain=KeyDomain.SESSION) != raw:
        raise CryptoError("Encrypted session round-trip verification failed.")

    rollback_blob = encrypt_bytes(raw, master_key=master_key, domain=KeyDomain.BACKUP)
    write_private_file(target_rollback, rollback_blob)
    write_private_file(target_vault, encrypted)

    if remove_plaintext and session_path.exists():
        session_path.unlink()

    return SessionMigrationResult(
        vault_path=target_vault,
        rollback_path=target_rollback,
        removed_sidecars=removed_sidecars,
    )


def rollback_session_migration(
    *,
    vault_path: Path,
    rollback_path: Path,
    session_path: Path,
    master_key: bytes,
) -> Path:
    """Restore the pre-migration plaintext session from *rollback_path*."""
    if not rollback_path.exists():
        raise CryptoError(f"Rollback snapshot not found: {rollback_path}")

    raw = decrypt_bytes(rollback_path.read_bytes(), master_key=master_key, domain=KeyDomain.BACKUP)
    if not raw.startswith(SQLITE_MAGIC):
        raise CryptoError("Rollback snapshot does not contain a valid SQLite session.")

    write_private_file(session_path, raw)
    if vault_path.exists():
        vault_path.unlink()
    return session_path


def export_encrypted_session_env(raw_session: bytes, *, master_key: bytes) -> str:
    """Produce a ``TGAGENT_SESSION_ENC`` payload from raw SQLite session bytes."""
    if not raw_session.startswith(SQLITE_MAGIC):
        raise CryptoError("Session payload is not a valid SQLite database.")
    envelope = encrypt_bytes(raw_session, master_key=master_key, domain=KeyDomain.SESSION)
    return base64.b64encode(envelope).decode("ascii")


def import_encrypted_session_env(encoded: str, *, master_key: bytes) -> bytes:
    """Decode and decrypt a ``TGAGENT_SESSION_ENC`` payload, failing closed."""
    try:
        envelope = base64.b64decode(encoded.strip(), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise CryptoError(f"TGAGENT_SESSION_ENC is not valid base64: {exc}") from exc
    raw = decrypt_bytes(envelope, master_key=master_key, domain=KeyDomain.SESSION)
    if not raw.startswith(SQLITE_MAGIC):
        raise CryptoError("Decrypted session payload is not a valid SQLite database.")
    return raw
