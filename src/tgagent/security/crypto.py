"""Authenticated at-rest encryption and HKDF/scrypt key derivation (ADR-0005)."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import os
import secrets
from enum import StrEnum
from typing import Final

import pyaes  # type: ignore[import-untyped]

from tgagent.errors import CryptoError

ENVELOPE_MAGIC: Final = b"TGENC1\x00\x01"
_SALT_LEN: Final = 16
_IV_LEN: Final = 16
_TAG_LEN: Final = 32
_KEY_LEN: Final = 32
_MIN_ENVELOPE_LEN: Final = len(ENVELOPE_MAGIC) + _SALT_LEN + _IV_LEN + _TAG_LEN


class KeyDomain(StrEnum):
    """Explicit key-separation domains for HKDF subkey derivation."""

    SESSION = "tgagent:v1:session"
    BACKUP = "tgagent:v1:backup"
    STORAGE = "tgagent:v1:storage"
    RECOVERY = "tgagent:v1:recovery"


def _hkdf_sha256(ikm: bytes, *, salt: bytes, info: bytes, length: int) -> bytes:
    """RFC 5869 HKDF using HMAC-SHA256."""
    if not ikm:
        raise CryptoError("Master key must not be empty.")
    prk = hmac.new(salt, ikm, hashlib.sha256).digest()
    okm = bytearray()
    block = b""
    counter = 1
    while len(okm) < length:
        block = hmac.new(prk, block + info + bytes([counter]), hashlib.sha256).digest()
        okm.extend(block)
        counter += 1
    return bytes(okm[:length])


def derive_domain_keys(
    master_key: bytes, *, domain: KeyDomain | str, salt: bytes
) -> tuple[bytes, bytes]:
    """Derive distinct 32-byte encryption and HMAC keys for *domain*."""
    if len(master_key) < _KEY_LEN:
        raise CryptoError("Master key is missing or shorter than 32 bytes.")
    info = str(domain).encode("utf-8")
    material = _hkdf_sha256(master_key, salt=salt, info=info, length=64)
    return material[:32], material[32:64]


def derive_key_from_passphrase(passphrase: str, salt: bytes) -> bytes:
    """Derive a 32-byte key from a user passphrase using scrypt."""
    if not passphrase:
        raise CryptoError("Passphrase must not be empty.")
    if len(salt) < _SALT_LEN:
        raise CryptoError("Salt must be at least 16 bytes.")
    return hashlib.scrypt(
        passphrase.encode("utf-8"),
        salt=salt,
        n=2**14,
        r=8,
        p=1,
        dklen=_KEY_LEN,
    )


def parse_master_key(raw: str | bytes) -> bytes:
    """Parse a raw or base64-encoded 32-byte master key, failing closed on errors."""
    if isinstance(raw, bytes):
        if len(raw) < _KEY_LEN:
            raise CryptoError("Master key must be at least 32 bytes.")
        return raw
    text = raw.strip()
    if not text:
        raise CryptoError("Master key is empty.")
    for decoder in (base64.urlsafe_b64decode, base64.b64decode):
        try:
            decoded = decoder(text.encode("ascii"))
        except (binascii.Error, ValueError, UnicodeEncodeError):
            continue
        if len(decoded) >= _KEY_LEN:
            return decoded
    raise CryptoError("Master key is malformed or shorter than 32 decoded bytes.")


def encrypt_bytes(
    plaintext: bytes,
    *,
    master_key: bytes,
    domain: KeyDomain | str,
    aad: bytes = b"",
) -> bytes:
    """Encrypt *plaintext* in a versioned Encrypt-then-MAC envelope."""
    salt = secrets.token_bytes(_SALT_LEN)
    iv = secrets.token_bytes(_IV_LEN)
    enc_key, mac_key = derive_domain_keys(master_key, domain=domain, salt=salt)

    counter = pyaes.Counter(int.from_bytes(iv, "big"))
    cipher = pyaes.AESModeOfOperationCTR(enc_key, counter=counter)
    ciphertext: bytes = bytes(cipher.encrypt(plaintext))

    header_and_body = ENVELOPE_MAGIC + salt + iv + ciphertext
    tag = hmac.new(
        mac_key,
        ENVELOPE_MAGIC + salt + iv + str(domain).encode("utf-8") + aad + ciphertext,
        hashlib.sha256,
    ).digest()
    return header_and_body + tag


def decrypt_bytes(
    envelope: bytes,
    *,
    master_key: bytes,
    domain: KeyDomain | str,
    aad: bytes = b"",
) -> bytes:
    """Verify MAC and decrypt *envelope*, failing closed on any mismatch."""
    if len(envelope) < _MIN_ENVELOPE_LEN:
        raise CryptoError("Encrypted envelope is truncated or malformed.")
    if not envelope.startswith(ENVELOPE_MAGIC):
        raise CryptoError("Unrecognized encrypted envelope header.")

    offset = len(ENVELOPE_MAGIC)
    salt = envelope[offset : offset + _SALT_LEN]
    offset += _SALT_LEN
    iv = envelope[offset : offset + _IV_LEN]
    offset += _IV_LEN
    ciphertext = envelope[offset:-_TAG_LEN]
    tag = envelope[-_TAG_LEN:]

    enc_key, mac_key = derive_domain_keys(master_key, domain=domain, salt=salt)
    expected_tag = hmac.new(
        mac_key,
        ENVELOPE_MAGIC + salt + iv + str(domain).encode("utf-8") + aad + ciphertext,
        hashlib.sha256,
    ).digest()
    if not hmac.compare_digest(tag, expected_tag):
        raise CryptoError(
            "Encrypted envelope integrity check failed (wrong key, domain, or corrupted data)."
        )

    counter = pyaes.Counter(int.from_bytes(iv, "big"))
    cipher = pyaes.AESModeOfOperationCTR(enc_key, counter=counter)
    decrypted: bytes = cipher.decrypt(ciphertext)
    return decrypted


def write_private_file(path: os.PathLike[str] | str, data: bytes) -> None:
    """Atomically write *data* with restrictive 0600 permissions (0700 parent on POSIX)."""
    from pathlib import Path

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        target.parent.chmod(0o700)

    tmp_path = target.with_name(f".{target.name}.{secrets.token_hex(6)}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    fd = os.open(tmp_path, flags, 0o600)
    try:
        view = memoryview(data)
        written = 0
        while written < len(view):
            written += os.write(fd, view[written:])
    finally:
        os.close(fd)
    if os.name != "nt":
        tmp_path.chmod(0o600)
    tmp_path.replace(target)
    if os.name != "nt":
        target.chmod(0o600)
