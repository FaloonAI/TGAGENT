# Upgrading, Migration, and R11 Recovery

This runbook covers safe upgrades to `1.0.0rc1`, schema migrations, SQLite-to-PostgreSQL portability, and encrypted backup/restore recovery (**R11**).

## Upgrading the package

### Python environment

```bash
pip install --upgrade "tgagent[anthropic]"   # or [openai], [postgres], [pgvector], [all]
tgagent version
```

### Docker

```bash
docker compose pull
docker compose up -d
docker compose logs -f
```

Your session file (`.session` or `.session.enc`) and database (`tgagent.db` or PostgreSQL database) are preserved outside the container image on the `tgagent-data` volume or external PostgreSQL instance.

## Forward-only database migrations

SQLite migrations (`_V1` through `_V9` in `1.0.0rc1`) and PostgreSQL migrations apply automatically on startup:

- **SQLite `_V9`** partitions conversations, scheduled tasks, chat watches, and audit entries by `account_id` (defaulting existing rows to `"default"`).
- Migrations run inside transactions and are **forward-only**: starting an older binary against a newer schema version fails closed with `DatabaseError` rather than corrupting data.
- **Always take an encrypted backup before upgrading major/minor releases.**

## Migrating between SQLite and PostgreSQL

Use the built-in portability commands with the active accounts stopped (no concurrent writer holding `AccountSessionLock`):

```bash
# 1. Export full snapshot (plaintext JSON or TGENC1 encrypted archive)
tgagent storage export ./backup/snapshot.json
# Or encrypted using MasterKeyStore:
tgagent storage export ./backup/snapshot.tgenc --encrypt

# 2. Switch configuration to Postgres (e.g. TGAGENT_STORAGE__BACKEND=postgres)
# and import into the target database (verifies SHA-256 checksums and creates rollback state)
tgagent storage import ./backup/snapshot.json --clear-existing

# 3. Roll back to the pre-import rollback snapshot path printed by `storage import`
tgagent storage rollback <rollback-path>
```

See [Configuration](configuration.md) and [Deployment](deployment.md) for PostgreSQL and `pgvector` settings (`psycopg[binary]>=3.2`, Windows `SelectorEventLoop` handling).

## R11 Backup, Restore, and Key Rotation Runbook

### 1. Encrypt local Telegram sessions at rest

```bash
tgagent session-encrypt
```

This creates `.session.enc` encrypted with `MasterKeyStore` (`KeyDomain.SESSION`) and exports `TGAGENT_SESSION_ENC` cleanly for container deployments via `tgagent session-export --encrypted`.

### 2. Create an encrypted backup (`tgagent backup`)

```bash
tgagent backup --output ./backups/tgagent-backup.enc
```

`tgagent backup` packages `.session`, `.session.enc`, SQLite database files, and active YAML policy files with per-file SHA-256 manifests (`manifest.json`), then encrypts the archive using `KeyDomain.BACKUP`.

### 3. Verify fail-closed restore (`tgagent restore`)

- Corrupt archives, modified ciphertext, mismatched SHA-256 manifests, or missing/wrong master keys abort restore with `CryptoError` without partial restores over valid state.
- Restore into a clean directory or disaster-recovery host:

```bash
tgagent restore --backup-file ./backups/tgagent-backup.enc --target-dir ./data-restored
```

### 4. Rotate the master key (`tgagent rotate-key`)

```bash
tgagent rotate-key --key-file ./master.key --recovery-output ./backups/master.recovery
```

`rotate_master_key()` re-encrypts `.session.enc` vaults under the new key, verifies round-trip decryption before replacing files, saves the new key in `MasterKeyStore`, and optionally writes a passphrase-protected recovery bundle (`KeyDomain.RECOVERY`). Store the recovery bundle and passphrase offline separately from the backup archive.
