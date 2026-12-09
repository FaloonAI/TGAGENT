# ADR-0008 (ADR-N09): Optional PostgreSQL Storage and Multi-Account Isolation

- Status: Accepted (B17)
- Date: 2026-12-09
- References: `docs/next/BACKLOG.md` (B17), `docs/next/ARCHITECTURE.md` (ADR-N09), `docs/next/AIGOPUSHTG_REFERENCE.md` (R04, R09, R10, R12), `docs/next/AUDIT.md` (A12)

## Context

Static audit finding A12 and backlog task B17 address two optional scale-out extensions without breaking the lightweight local SQLite single-account experience:

1. **Optional PostgreSQL storage parity & vector indexing:** `tgagent.storage.base.Storage` already decouples domain logic from persistence through eight narrow repository protocols. Adding PostgreSQL support (with optional `pgvector`) must preserve zero-config SQLite for default installs while guaranteeing behavioral parity, safe migrations, and lossless export/import with rollback.
2. **Multiple Telegram accounts (`R09`–`R10`):** `Settings`, `Application`, and `TelegramClientManager` were wired to a single `session_path` and single client lifecycle, while `conversations`, `scheduled_tasks`, `chat_watches`, and `audit_log` lacked an explicit `account_id` partition key. Running multiple accounts requires isolated credentials, session locks, quotas, schedulers, health/reconnect loops, and fail-closed pause/revocation without platform rate-limit evasion or cross-account data leakage.

## Decision

1. **SQLite default preserved; optional `postgres` and `pgvector` extras:**
   - Base `pip install tgagent` retains `aiosqlite` only (`StorageSettings.backend = "sqlite"`).
   - Optional extras `tgagent[postgres]` (`psycopg[binary]>=3.2`) and `tgagent[pgvector]` (`pgvector>=0.3`, `tgagent[postgres]`) enable PostgreSQL runtime connectivity without adding mandatory native dependencies to the base wheel.
   - `StorageSettings` adds `backend: Literal["sqlite", "postgres"] = "sqlite"`, `postgres_dsn`, `postgres_schema`, `postgres_min_pool_size`, `postgres_max_pool_size`, `postgres_connect_timeout_seconds`, `pgvector_enabled`, and `pgvector_dimensions`.

2. **Protocol-driven `PostgresStorage` and contract parity:**
   - `tgagent.storage.postgres.PostgresStorage` implements all eight `Storage` repository protocols (`ConversationRepository`, `MemoryRepository`, `TaskRepository`, `WatchRepository`, `AuditRepository`, `PersonaRepository`, `SubscriptionRepository`, `NotificationRepository`) behind a thin async `PgPool` / `PgConnection` `Protocol`.
   - When `pgvector_enabled=True`, semantic memory embeddings map to `vector(D)` with cosine similarity ordering; when `pgvector_enabled=False`, embeddings persist as `JSONB` / `DOUBLE PRECISION[]` with deterministic in-app cosine scoring so neither PostgreSQL core nor offline tests require the `pgvector` extension.
   - Both `SQLiteStorage` and `PostgresStorage` pass the same parametrized repository contract suite. Offline CI exercises `PostgresStorage` against a deterministic in-process PostgreSQL protocol/SQL adapter, while live PostgreSQL servers can be targeted via `PsycopgPoolAdapter` (`TGAGENT_TEST_POSTGRES_DSN`).

3. **Versioned export/import and pre-import rollback (`SQLite <-> PostgreSQL`):**
   - `tgagent.storage.portability` exports and imports a canonical JSON snapshot across any `Storage` implementation (`schema_version`, SHA-256 checksum, deterministic ordering, and all eight repositories).
   - Before mutating a destination store during import, the importer writes a pre-import rollback snapshot (optionally sealed in an authenticated `TGENC1` backup envelope via `tgagent.security.backup`) and restores or rolls back cleanly on verification failure or explicit rollback (`tgagent storage export|import`).

4. **Multi-account isolation: separate process/profile by default + coordinated lifecycle (`R09`–`R10`):**
   - **Profile / process isolation by default:** `Settings.accounts` (`dict[str, AccountProfileConfig]`) and `Settings.active_account` (`--account` / `TGAGENT_ACTIVE_ACCOUNT`) resolve independent credentials (`api_id`, `api_hash`, `phone`, `proxy`), `session_name`, model/persona defaults, and outbound limits. Account `"default"` preserves existing paths (`<data_dir>/sessions`, `<data_dir>/tgagent.db`, `<data_dir>/media`); named accounts `<id>` automatically isolate under `<data_dir>/accounts/<id>/` unless overridden.
   - **Exclusive session locks (`tgagent/telegram/locks.py`):** `AccountSessionLock` acquires an OS-level advisory lock (`fcntl.flock` on POSIX, `msvcrt.locking` on Windows) plus metadata marker on the target session path, failing closed (`AccountLockError`) if another process already holds that session.
   - **Explicit `account_id` partitioning (`_V9`):** SQLite migration `_V9` and the PostgreSQL schema include `account_id` on `conversations`, `scheduled_tasks`, `chat_watches`, and `audit_log` alongside existing `account_id`/`scope_key` partitioning on memory, consents, personas, subscriptions, and owner notifications. Repository helpers scope queries to the active `account_id` so cross-account leakage is prevented by construction.
   - **Independent lifecycle, bounded reconnect, and fail-closed pause (`tgagent/telegram/accounts.py`):** `AccountLifecycleManager` coordinates independent `AccountHandle` instances — each owning its own `TelegramClientManager`, `AccountSessionLock`, `PermissionEngine` quotas/budgets, and `Scheduler` (`lease_owner = f"{host}:{account_id}"`). `ReconnectPolicy` applies bounded exponential backoff with max attempts and strictly honors `FLOOD_WAIT` cooldowns (`delay >= flood_wait`) without proxy hopping, credential sharing, or cross-account traffic shifting to evade platform limits. Pausing an account (`manual_pause=True`) cancels or blocks queued dispatches on that account immediately (`R12`) while leaving sibling accounts unaffected.

5. **Administrative control (`R09`, `LANGUAGE.md`):**
   - `RuntimeAdmin`, `AdminAPI` (`/api/v1/accounts` list, health/status, pause/resume, model-profile and persona assignment under RBAC + `PermissionEngine`), and `tgagent accounts` CLI commands manage account profiles with Russian default localization (`ru`, explicit `en` opt-in).

## Consequences

- Base installation and single-account SQLite deployments continue working identically with zero configuration changes.
- Multi-account operators run separate isolated processes per `--account` profile by default, and coordinated hosts enforce strict per-account locks, storage scopes, budgets, leases, and bounded reconnects.
- Offline CI covers PostgreSQL SQL/contract parity without needing an external PostgreSQL daemon, while `psycopg`/`pgvector` enable production PostgreSQL deployments when installed explicitly.
