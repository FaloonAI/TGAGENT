"""Master key management, restrictive permissions, rotation, and recovery (ADR-0005)."""

from __future__ import annotations

import base64
import os
import secrets
import stat
from dataclasses import dataclass
from pathlib import Path

from tgagent.errors import CryptoError
from tgagent.security.crypto import (
    KeyDomain,
    decrypt_bytes,
    derive_key_from_passphrase,
    encrypt_bytes,
    parse_master_key,
    write_private_file,
)

_RECOVERY_SALT_LEN = 16


@dataclass(frozen=True, slots=True)
class RotationResult:
    """Outcome of a master key rotation."""

    new_key: bytes
    rotated_vaults: tuple[Path, ...]
    recovery_path: Path | None


class MasterKeyStore:
    """Loads, validates, and creates 32-byte master keys with strict POSIX modes."""

    def __init__(
        self,
        *,
        key_file: Path | None = None,
        env_var: str = "TGAGENT_MASTER_KEY",
        key_file_env: str = "TGAGENT_MASTER_KEY_FILE",
        allow_permissive_mode: bool = False,
    ) -> None:
        self._key_file = key_file
        self._env_var = env_var
        self._key_file_env = key_file_env
        self._allow_permissive_mode = allow_permissive_mode

    @property
    def key_file(self) -> Path | None:
        if self._key_file is not None:
            return self._key_file
        env_path = os.environ.get(self._key_file_env, "").strip()
        return Path(env_path) if env_path else None

    def _assert_safe_permissions(self, path: Path) -> None:
        if os.name == "nt" or self._allow_permissive_mode:
            return
        mode = stat.S_IMODE(path.stat().st_mode)
        if mode & 0o077:
            raise CryptoError(
                f"Master key file {path} has overly permissive mode {oct(mode)}; expected 0600."
            )

    def load_key(self) -> bytes:
        """Load the master key from key file or environment; fail closed if missing."""
        path = self.key_file
        if path is not None and path.exists():
            self._assert_safe_permissions(path)
            return parse_master_key(path.read_text(encoding="utf-8"))

        env_val = os.environ.get(self._env_var, "").strip()
        if env_val:
            return parse_master_key(env_val)

        raise CryptoError(
            "Master key is missing. Configure TGAGENT_MASTER_KEY or TGAGENT_MASTER_KEY_FILE."
        )

    def save_key(self, master_key: bytes) -> Path:
        """Persist *master_key* base64-encoded with 0600 permissions."""
        path = self.key_file
        if path is None:
            raise CryptoError("Cannot save master key without a configured key_file path.")
        if len(master_key) < 32:
            raise CryptoError("Master key must be at least 32 bytes.")
        encoded = base64.urlsafe_b64encode(master_key).decode("ascii") + "\n"
        write_private_file(path, encoded.encode("utf-8"))
        return path

    def get_or_create_key(self) -> bytes:
        """Load existing master key or generate and store a fresh 32-byte key."""
        try:
            return self.load_key()
        except CryptoError:
            path = self.key_file
            if path is None or path.exists():
                raise
            fresh = secrets.token_bytes(32)
            self.save_key(fresh)
            return fresh


def rotate_master_key(
    *,
    key_store: MasterKeyStore,
    vault_paths: list[Path],
    recovery_passphrase: str | None = None,
    recovery_output: Path | None = None,
    domain: KeyDomain = KeyDomain.SESSION,
) -> RotationResult:
    """Rotate the master key, re-encrypting every vault atomically."""
    old_key = key_store.load_key()
    new_key = secrets.token_bytes(32)

    decrypted_vaults: list[tuple[Path, bytes]] = []
    for path in vault_paths:
        plaintext = decrypt_bytes(path.read_bytes(), master_key=old_key, domain=domain)
        decrypted_vaults.append((path, plaintext))

    rotated: list[Path] = []
    for path, plaintext in decrypted_vaults:
        reencrypted = encrypt_bytes(plaintext, master_key=new_key, domain=domain)
        # Verify before overwriting.
        if decrypt_bytes(reencrypted, master_key=new_key, domain=domain) != plaintext:
            raise CryptoError(f"Key rotation verification failed for {path}.")
        write_private_file(path, reencrypted)
        rotated.append(path)

    key_store.save_key(new_key)

    created_recovery: Path | None = None
    if recovery_output is not None:
        if not recovery_passphrase:
            raise CryptoError("A recovery passphrase is required when recovery_output is set.")
        salt = secrets.token_bytes(_RECOVERY_SALT_LEN)
        recovery_key = derive_key_from_passphrase(recovery_passphrase, salt)
        bundle = salt + encrypt_bytes(new_key, master_key=recovery_key, domain=KeyDomain.RECOVERY)
        write_private_file(recovery_output, bundle)
        created_recovery = recovery_output

    return RotationResult(
        new_key=new_key,
        rotated_vaults=tuple(rotated),
        recovery_path=created_recovery,
    )


def recover_master_key(recovery_path: Path, *, passphrase: str) -> bytes:
    """Recover a master key from an encrypted recovery bundle."""
    raw = recovery_path.read_bytes()
    if len(raw) <= _RECOVERY_SALT_LEN:
        raise CryptoError("Recovery bundle is truncated or malformed.")
    salt, envelope = raw[:_RECOVERY_SALT_LEN], raw[_RECOVERY_SALT_LEN:]
    recovery_key = derive_key_from_passphrase(passphrase, salt)
    return decrypt_bytes(envelope, master_key=recovery_key, domain=KeyDomain.RECOVERY)
