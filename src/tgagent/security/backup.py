"""Encrypted backup and restore covering session, SQLite DB/WAL, metadata, and downloads."""

from __future__ import annotations

import hashlib
import io
import os
import sqlite3
import tarfile
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from pydantic import BaseModel, Field

from tgagent.errors import CryptoError
from tgagent.security.crypto import KeyDomain, decrypt_bytes, encrypt_bytes, write_private_file


class BackupManifest(BaseModel):
    """Manifest embedded inside an encrypted backup archive."""

    version: int = 1
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    files: list[str] = Field(default_factory=list)
    sha256: dict[str, str] = Field(default_factory=dict)


def _checkpoint_sqlite(db_path: Path) -> None:
    if not db_path.exists():
        return
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        conn.close()
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = Path(f"{db_path}{suffix}")
        if sidecar.exists() and sidecar.stat().st_size == 0:
            sidecar.unlink()


def _add_bytes_to_tar(tar: tarfile.TarFile, arcname: str, data: bytes) -> None:
    info = tarfile.TarInfo(name=arcname)
    info.size = len(data)
    info.mode = 0o600
    tar.addfile(info, io.BytesIO(data))


def create_encrypted_backup(
    *,
    output_path: Path,
    master_key: bytes,
    session_path: Path | None = None,
    database_path: Path | None = None,
    downloads_dir: Path | None = None,
    metadata_paths: list[Path] | None = None,
) -> BackupManifest:
    """Create an authenticated encrypted backup covering session, DB, metadata, and downloads."""
    if len(master_key) < 32:
        raise CryptoError("Master key is missing or shorter than 32 bytes.")

    entries: list[tuple[str, bytes]] = []
    if session_path is not None:
        if session_path.exists():
            entries.append((f"sessions/{session_path.name}", session_path.read_bytes()))
        enc_session_path = session_path.with_suffix(".session.enc")
        if enc_session_path != session_path and enc_session_path.exists():
            entries.append((f"sessions/{enc_session_path.name}", enc_session_path.read_bytes()))

    if database_path is not None and database_path.exists():
        _checkpoint_sqlite(database_path)
        entries.append((database_path.name, database_path.read_bytes()))

    if downloads_dir is not None and downloads_dir.exists():
        for file_path in sorted(p for p in downloads_dir.rglob("*") if p.is_file()):
            rel = file_path.relative_to(downloads_dir).as_posix()
            entries.append((f"media/{rel}", file_path.read_bytes()))

    entries.extend(
        (meta_path.name, meta_path.read_bytes())
        for meta_path in metadata_paths or []
        if meta_path.exists() and meta_path.is_file()
    )

    manifest = BackupManifest(
        files=[name for name, _ in entries],
        sha256={name: hashlib.sha256(data).hexdigest() for name, data in entries},
    )

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        _add_bytes_to_tar(tar, "manifest.json", manifest.model_dump_json(indent=2).encode("utf-8"))
        for arcname, data in entries:
            _add_bytes_to_tar(tar, arcname, data)

    encrypted = encrypt_bytes(buf.getvalue(), master_key=master_key, domain=KeyDomain.BACKUP)
    write_private_file(output_path, encrypted)
    return manifest


def _safe_rel_path(name: str) -> Path:
    posix = PurePosixPath(name)
    if posix.is_absolute() or ".." in posix.parts or not posix.parts:
        raise CryptoError(f"Unsafe path in backup archive: {name!r}")
    return Path(*posix.parts)


def restore_encrypted_backup(
    backup_path: Path,
    *,
    target_data_dir: Path,
    master_key: bytes,
) -> BackupManifest:
    """Decrypt, verify, and restore an encrypted backup archive into *target_data_dir*."""
    if not backup_path.exists():
        raise CryptoError(f"Backup archive not found: {backup_path}")

    tar_bytes = decrypt_bytes(
        backup_path.read_bytes(), master_key=master_key, domain=KeyDomain.BACKUP
    )
    target_data_dir.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        target_data_dir.chmod(0o700)

    extracted: dict[str, bytes] = {}
    with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:gz") as tar:
        for member in tar.getmembers():
            if not member.isreg():
                continue
            rel = _safe_rel_path(member.name)
            file_obj = tar.extractfile(member)
            if file_obj is None:
                continue
            extracted[rel.as_posix()] = file_obj.read()

    if "manifest.json" not in extracted:
        raise CryptoError("Backup archive is missing manifest.json.")
    manifest = BackupManifest.model_validate_json(extracted["manifest.json"].decode("utf-8"))

    for rel_name in manifest.files:
        if rel_name not in extracted:
            raise CryptoError(f"Backup archive is missing declared file {rel_name!r}.")
        payload = extracted[rel_name]
        expected_hash = manifest.sha256.get(rel_name)
        if expected_hash and hashlib.sha256(payload).hexdigest() != expected_hash:
            raise CryptoError(f"Checksum mismatch while restoring {rel_name!r}.")
        dest = target_data_dir / _safe_rel_path(rel_name)
        write_private_file(dest, payload)

    return manifest
