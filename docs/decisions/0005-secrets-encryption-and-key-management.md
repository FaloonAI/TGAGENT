# ADR 0005 (ADR-N03) — Secrets Encryption, Key Management, and Persistence Hardening

**Status:** Accepted · **Date:** 2026-12-08

## Context

Static audit finding A05 and backlog item B04 identified critical gaps in secret storage, session transport, backup protection, and redaction boundaries:

1. **Plaintext session transport (`TGAGENT_SESSION_B64`):** `docker/entrypoint.py` accepted a raw base64-encoded Telethon SQLite session via `TGAGENT_SESSION_B64`. Base64 is encoding, not encryption; leaking an environment snapshot or container spec exposed a live Telegram session.
2. **No at-rest encryption or key separation:** Neither Telethon `.session` artifacts nor exported backups had authenticated at-rest encryption, key derivation, domain key separation, rotation, or documented recovery.
3. **SQLite WAL/temp & downloads exposure:** SQLite WAL (`-wal`, `-shm`, `-journal`) and `media.download_dir` could leave sensitive conversation state or private downloaded media with permissive permissions or uncheckpointed WAL tails during backup/migration.
4. **Redaction gaps beyond logs:** While `observability/redaction.py` redacted `structlog` records, unhandled crash tracebacks (`sys.excepthook`), CLI process arguments (`argv`), and backup/session error paths needed explicit redaction and `argv` secret prohibition.

## Decision

1. **Authenticated Envelope & Offline-Capable Primitives (`security/crypto.py`):**
   - Define a versioned binary envelope `TGENC1\x00\x01`:
     - Header (`8` bytes magic+version) + `salt` (`16` bytes) + `iv` (`16` bytes) + `ciphertext` + `tag` (`32` bytes HMAC-SHA256).
   - **Key Derivation:**
     - **Passphrase KDF:** `hashlib.scrypt` (`n=2**14`, `r=8`, `p=1`, `dklen=32`) with a random 16-byte salt.
     - **Domain Key Separation (HKDF-SHA256, RFC 5869):** Derive distinct 64-byte key material per domain (`enc_key || mac_key`) using explicit domain labels (`tgagent:v1:session`, `tgagent:v1:backup`, `tgagent:v1:storage`, `tgagent:v1:recovery`). Compromising or rotating one domain subkey does not leak another domain.
   - **Authenticated Encryption (Encrypt-then-MAC):**
     - Encrypt payload with `AES-256-CTR` (`pyaes.AESModeOfOperationCTR`, already in the offline dependency tree via Telethon) using `enc_key` and 16-byte random `iv`, then authenticate `header || salt || iv || aad || ciphertext` with `HMAC-SHA256(mac_key, ...)`.
     - Verify the HMAC tag in constant time (`hmac.compare_digest`) **before** decrypting. Any missing key, wrong key, wrong domain/AAD, or single-byte tampering fails closed (`CryptoError`).
     - An optional `cryptography` (`AES-256-GCM`) backend may be plugged in behind the same envelope interface without changing key separation or fail-closed semantics.

2. **Key Management, Permissions, Rotation, and Recovery (`security/keystore.py`):**
   - `MasterKeyStore` resolves the master key from (in priority order): explicit `TGAGENT_MASTER_KEY_FILE` (`0600` file, `0700` parent), `TGAGENT_MASTER_KEY` environment variable, or a local key file generated with `os.O_CREAT | os.O_EXCL` at `0600` inside `data_dir` (`0700`).
   - On POSIX, loading a key file with group/other permissions (`mode & 0o077 != 0`) fails closed (`CryptoError`) unless explicitly overridden in non-production tests.
   - **Rotation & Recovery:** `rotate_master_key(...)` generates or accepts a new master key, re-encrypts session/backup artifacts atomically, produces an encrypted recovery bundle (`recovery` domain) if requested, and verifies decryption before removing old artifacts.

3. **Encrypted Session Vault, Migration, Rollback, and Docker Transport (`security/session_vault.py`, `docker/entrypoint.py`):**
   - Encrypted at-rest session file: `<session_name>.session.enc` encrypted under the `session` domain key.
   - **Migration & Rollback:** `migrate_session_to_encrypted` validates SQLite magic (`SQLite format 3\x00`), checkpoints/cleans any `-wal`/`-shm`/`-journal` sidecars, writes a pre-migration rollback snapshot, creates `.session.enc` atomically (`0600`), verifies round-trip decryption, and removes the plaintext `.session`. `rollback_session_migration` restores the original session if needed.
   - **Docker Entrypoint:** Prefer `TGAGENT_SESSION_ENC` (base64 of the authenticated `TGENC1` envelope) decrypted with `TGAGENT_MASTER_KEY` / `TGAGENT_MASTER_KEY_FILE` under the `session` domain key. Missing or wrong key fails closed (`exit 1`). Legacy `TGAGENT_SESSION_B64` emits a deprecation warning and is rejected when `TGAGENT_ALLOW_LEGACY_SESSION_B64=0`.

4. **Encrypted Backup/Restore & SQLite/Download Hardening (`security/backup.py`, `storage/sqlite.py`, `config/settings.py`):**
   - Backups package the SQLite database (after `PRAGMA wal_checkpoint(TRUNCATE)`), session artifact, metadata manifest, and `media.download_dir` files inside a `TGENC1` envelope encrypted with the `backup` domain key.
   - Restoring a backup fails closed on missing/wrong key or tampered ciphertext, and restores files atomically with `0600` file / `0700` directory permissions.
   - `Settings.ensure_directories()` enforces `0700` on `media.download_dir` as well as `data_dir`, `session_dir`, and `database_path.parent`. `SQLiteStorage.close()` runs `PRAGMA wal_checkpoint(TRUNCATE)` and tightens DB/WAL/SHM permissions to `0600` on POSIX.

5. **Redaction Across Logs, `argv`, Crash Output, and CLI/UI (`observability/redaction.py`, `interfaces/cli.py`):**
   - CLI commands never accept raw secrets, keys, or passphrases as command-line flags (`argv`); only key-file paths, environment variables, or stdin/interactive prompts are accepted.
   - `redact_argv` and `install_redacted_excepthook` ensure tracebacks, crash dumps, and CLI error messages pass through `redact_text`.

## Consequences

- Plaintext `TGAGENT_SESSION_B64` is replaced by authenticated encrypted session transport (`TGAGENT_SESSION_ENC`) in the recommended production flow, with deterministic migration and rollback.
- Compromising a backup or storage key does not compromise another domain, and missing/wrong keys fail closed everywhere.
- SQLite WAL/temp files, metadata, downloads, logs, `argv`, and crash output are covered by consistent permission and redaction boundaries.
