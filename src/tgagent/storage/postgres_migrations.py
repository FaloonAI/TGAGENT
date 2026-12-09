"""Versioned PostgreSQL schema migrations with optional pgvector support (ADR-0008)."""

from __future__ import annotations

import re
from typing import Final

PostgresMigration = tuple[int, str, tuple[str, ...]]
_SAFE_SCHEMA_RE: Final = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def render_postgres_migrations(
    *,
    schema: str = "public",
    pgvector_enabled: bool = False,
    pgvector_dimensions: int = 384,
) -> tuple[PostgresMigration, ...]:
    """Build ordered forward-only PostgreSQL migrations."""
    if not _SAFE_SCHEMA_RE.fullmatch(schema):
        raise ValueError(f"Unsafe PostgreSQL schema identifier: {schema!r}")
    if pgvector_dimensions < 8 or pgvector_dimensions > 4096:
        raise ValueError("pgvector_dimensions must be within [8, 4096]")

    preamble: list[str] = []
    if schema != "public":
        preamble.append(f"CREATE SCHEMA IF NOT EXISTS {schema}")
    if pgvector_enabled:
        preamble.append("CREATE EXTENSION IF NOT EXISTS vector")

    vector_col = (
        f"vector_pg vector({pgvector_dimensions})" if pgvector_enabled else "vector_pg TEXT"
    )

    v1: tuple[str, ...] = (
        *preamble,
        """
            CREATE TABLE IF NOT EXISTS conversations (
                id         TEXT PRIMARY KEY,
                title      TEXT NOT NULL DEFAULT '',
                account_id TEXT NOT NULL DEFAULT 'default',
                created_at TIMESTAMPTZ NOT NULL,
                updated_at TIMESTAMPTZ NOT NULL,
                metadata   JSONB NOT NULL DEFAULT '{}'
            )
            """,
        "CREATE INDEX IF NOT EXISTS idx_pg_conversations_updated ON conversations(updated_at DESC)",
        "CREATE INDEX IF NOT EXISTS idx_pg_conversations_account ON conversations(account_id, updated_at DESC)",
        """
            CREATE TABLE IF NOT EXISTS messages (
                id              TEXT PRIMARY KEY,
                conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
                role            TEXT NOT NULL,
                content         JSONB NOT NULL,
                created_at      TIMESTAMPTZ NOT NULL,
                token_estimate  INTEGER NOT NULL DEFAULT 0
            )
            """,
        "CREATE INDEX IF NOT EXISTS idx_pg_messages_conversation ON messages(conversation_id)",
        """
            CREATE TABLE IF NOT EXISTS memory_facts (
                id                TEXT PRIMARY KEY,
                key               TEXT NOT NULL,
                value             TEXT NOT NULL,
                category          TEXT NOT NULL DEFAULT 'general',
                source            TEXT NOT NULL DEFAULT 'agent',
                created_at        TIMESTAMPTZ NOT NULL,
                updated_at        TIMESTAMPTZ NOT NULL,
                scope_key         TEXT NOT NULL,
                profile_id        TEXT NOT NULL DEFAULT 'default',
                account_id        TEXT NOT NULL DEFAULT 'default',
                chat_id           TEXT,
                participant_id    TEXT,
                kind              TEXT NOT NULL DEFAULT 'fact',
                provenance_ref    TEXT NOT NULL DEFAULT '',
                consent_ref       TEXT,
                expires_at        TIMESTAMPTZ,
                quarantined       BOOLEAN NOT NULL DEFAULT FALSE,
                embedding_version TEXT,
                UNIQUE(scope_key, key)
            )
            """,
        "CREATE INDEX IF NOT EXISTS idx_pg_memory_scope ON memory_facts(scope_key, category)",
        """
            CREATE TABLE IF NOT EXISTS memory_context_entries (
                id             TEXT PRIMARY KEY,
                scope_key      TEXT NOT NULL,
                profile_id     TEXT NOT NULL DEFAULT 'default',
                account_id     TEXT NOT NULL DEFAULT 'default',
                chat_id        TEXT NOT NULL DEFAULT '',
                participant_id TEXT,
                dedup_key      TEXT NOT NULL,
                content        TEXT NOT NULL,
                provenance_ref TEXT NOT NULL DEFAULT '',
                consent_ref    TEXT,
                created_at     TIMESTAMPTZ NOT NULL,
                expires_at     TIMESTAMPTZ,
                UNIQUE(scope_key, dedup_key)
            )
            """,
        "CREATE INDEX IF NOT EXISTS idx_pg_ctx_scope ON memory_context_entries(scope_key, created_at DESC)",
        f"""
            CREATE TABLE IF NOT EXISTS memory_embeddings (
                fact_id           TEXT PRIMARY KEY,
                scope_key         TEXT NOT NULL,
                embedding_version TEXT NOT NULL,
                content_hash      TEXT NOT NULL,
                dimensions        INTEGER NOT NULL,
                vector_json       TEXT NOT NULL,
                {vector_col},
                updated_at        TIMESTAMPTZ NOT NULL
            )
            """,
        "CREATE INDEX IF NOT EXISTS idx_pg_emb_scope ON memory_embeddings(scope_key, embedding_version)",
        """
            CREATE TABLE IF NOT EXISTS memory_summaries (
                id                  TEXT PRIMARY KEY,
                scope_key           TEXT NOT NULL UNIQUE,
                profile_id          TEXT NOT NULL DEFAULT 'default',
                account_id          TEXT NOT NULL DEFAULT 'default',
                chat_id             TEXT,
                participant_id      TEXT,
                summary_text        TEXT NOT NULL,
                source_fact_ids     JSONB NOT NULL DEFAULT '[]',
                source_consent_refs JSONB NOT NULL DEFAULT '[]',
                status              TEXT NOT NULL DEFAULT 'active',
                invalidation_reason TEXT,
                created_at          TIMESTAMPTZ NOT NULL,
                updated_at          TIMESTAMPTZ NOT NULL
            )
            """,
        """
            CREATE TABLE IF NOT EXISTS personas (
                persona_id            TEXT NOT NULL,
                version               INTEGER NOT NULL,
                name                  TEXT NOT NULL,
                role_description      TEXT NOT NULL DEFAULT '',
                style_rules           TEXT NOT NULL DEFAULT '',
                tone                  TEXT NOT NULL DEFAULT '',
                conversation_language TEXT NOT NULL DEFAULT 'ru',
                status                TEXT NOT NULL DEFAULT 'active',
                created_by            TEXT NOT NULL DEFAULT 'owner',
                created_at            TIMESTAMPTZ NOT NULL,
                updated_at            TIMESTAMPTZ NOT NULL,
                PRIMARY KEY (persona_id, version)
            )
            """,
        """
            CREATE TABLE IF NOT EXISTS persona_assignments (
                scope_key         TEXT PRIMARY KEY,
                persona_id        TEXT NOT NULL,
                persona_version   INTEGER,
                override_style    TEXT,
                override_language TEXT,
                assigned_by       TEXT NOT NULL DEFAULT 'owner',
                assigned_at       TIMESTAMPTZ NOT NULL
            )
            """,
        """
            CREATE TABLE IF NOT EXISTS persona_examples (
                example_id      TEXT PRIMARY KEY,
                persona_id      TEXT NOT NULL,
                scope_key       TEXT NOT NULL,
                user_input      TEXT NOT NULL,
                assistant_reply TEXT NOT NULL,
                source          TEXT NOT NULL,
                consent_ref     TEXT,
                created_at      TIMESTAMPTZ NOT NULL
            )
            """,
        "CREATE INDEX IF NOT EXISTS idx_pg_persona_examples ON persona_examples(persona_id, scope_key)",
        """
            CREATE TABLE IF NOT EXISTS scheduled_tasks (
                id                TEXT PRIMARY KEY,
                name              TEXT NOT NULL UNIQUE,
                prompt            TEXT NOT NULL,
                kind              TEXT NOT NULL,
                expression        TEXT NOT NULL,
                timezone          TEXT NOT NULL DEFAULT 'UTC',
                enabled           BOOLEAN NOT NULL DEFAULT TRUE,
                next_run_at       TIMESTAMPTZ,
                last_run_at       TIMESTAMPTZ,
                last_status       TEXT,
                last_error        TEXT,
                run_count         INTEGER NOT NULL DEFAULT 0,
                created_at        TIMESTAMPTZ NOT NULL,
                owner             TEXT NOT NULL DEFAULT 'owner',
                account_id        TEXT NOT NULL DEFAULT 'default',
                scope_key         TEXT NOT NULL DEFAULT '',
                revision          INTEGER NOT NULL DEFAULT 0,
                lease_owner       TEXT,
                lease_until       TIMESTAMPTZ,
                attempt           INTEGER NOT NULL DEFAULT 0,
                max_attempts      INTEGER NOT NULL DEFAULT 3,
                idempotency_key   TEXT,
                effect_dispatched BOOLEAN NOT NULL DEFAULT FALSE,
                cancelled_at      TIMESTAMPTZ,
                cancelled_by      TEXT,
                expires_at        TIMESTAMPTZ,
                consent_ref       TEXT,
                metadata          JSONB NOT NULL DEFAULT '{}'
            )
            """,
        "CREATE INDEX IF NOT EXISTS idx_pg_tasks_due ON scheduled_tasks(account_id, enabled, next_run_at)",
        """
            CREATE TABLE IF NOT EXISTS task_runs (
                run_id            TEXT PRIMARY KEY,
                task_id           TEXT NOT NULL REFERENCES scheduled_tasks(id) ON DELETE CASCADE,
                idempotency_key   TEXT NOT NULL,
                attempt           INTEGER NOT NULL,
                lease_owner       TEXT NOT NULL,
                state             TEXT NOT NULL,
                effect_dispatched BOOLEAN NOT NULL DEFAULT FALSE,
                started_at        TIMESTAMPTZ NOT NULL,
                finished_at       TIMESTAMPTZ,
                error             TEXT,
                UNIQUE(task_id, idempotency_key)
            )
            """,
        """
            CREATE TABLE IF NOT EXISTS chat_watches (
                id              TEXT PRIMARY KEY,
                chat_id         INTEGER NOT NULL,
                account_id      TEXT NOT NULL DEFAULT 'default',
                chat_title      TEXT NOT NULL DEFAULT '',
                instruction     TEXT NOT NULL,
                senders         JSONB NOT NULL DEFAULT '[]',
                enabled         BOOLEAN NOT NULL DEFAULT TRUE,
                created_at      TIMESTAMPTZ NOT NULL,
                expires_at      TIMESTAMPTZ,
                max_replies     INTEGER NOT NULL DEFAULT 20,
                reply_count     INTEGER NOT NULL DEFAULT 0,
                last_reply_at   TIMESTAMPTZ,
                stopped_because TEXT,
                metadata        JSONB NOT NULL DEFAULT '{}',
                UNIQUE(account_id, chat_id)
            )
            """,
        "CREATE INDEX IF NOT EXISTS idx_pg_watches_account ON chat_watches(account_id, enabled)",
        """
            CREATE TABLE IF NOT EXISTS audit_log (
                id               TEXT PRIMARY KEY,
                run_id           TEXT NOT NULL,
                conversation_id  TEXT,
                account_id       TEXT NOT NULL DEFAULT 'default',
                timestamp        TIMESTAMPTZ NOT NULL,
                method           TEXT NOT NULL,
                risk             TEXT NOT NULL,
                decision         TEXT NOT NULL,
                target           TEXT,
                argument_digest  TEXT NOT NULL DEFAULT '',
                argument_preview TEXT,
                succeeded        BOOLEAN NOT NULL DEFAULT TRUE,
                error            TEXT,
                duration_ms      DOUBLE PRECISION NOT NULL DEFAULT 0,
                suspicion        DOUBLE PRECISION NOT NULL DEFAULT 0,
                origin           TEXT NOT NULL DEFAULT 'tool'
            )
            """,
        "CREATE INDEX IF NOT EXISTS idx_pg_audit_account ON audit_log(account_id, timestamp DESC)",
        """
            CREATE TABLE IF NOT EXISTS event_subscriptions (
                id                TEXT PRIMARY KEY,
                scope_key         TEXT NOT NULL,
                account_id        TEXT NOT NULL DEFAULT 'default',
                chat_id           INTEGER NOT NULL,
                owner             TEXT NOT NULL DEFAULT 'owner',
                event_type        TEXT NOT NULL DEFAULT 'channel_post',
                filter_terms_json JSONB NOT NULL DEFAULT '[]',
                filter_enabled    BOOLEAN NOT NULL DEFAULT TRUE,
                enabled           BOOLEAN NOT NULL DEFAULT FALSE,
                cursor_message_id INTEGER NOT NULL DEFAULT 0,
                last_event_at     TIMESTAMPTZ,
                expires_at        TIMESTAMPTZ,
                quota_limit       INTEGER NOT NULL DEFAULT 50,
                quota_used        INTEGER NOT NULL DEFAULT 0,
                paused            BOOLEAN NOT NULL DEFAULT FALSE,
                pause_reason      TEXT,
                digest_mode       BOOLEAN NOT NULL DEFAULT FALSE,
                draft_allowed     BOOLEAN NOT NULL DEFAULT FALSE,
                consent_ref       TEXT,
                created_at        TIMESTAMPTZ NOT NULL,
                updated_at        TIMESTAMPTZ NOT NULL
            )
            """,
        "CREATE INDEX IF NOT EXISTS idx_pg_event_subs ON event_subscriptions(account_id, chat_id, event_type)",
        """
            CREATE TABLE IF NOT EXISTS subscription_events (
                id              TEXT PRIMARY KEY,
                subscription_id TEXT NOT NULL REFERENCES event_subscriptions(id) ON DELETE CASCADE,
                scope_key       TEXT NOT NULL,
                event_key       TEXT NOT NULL,
                message_id      INTEGER NOT NULL,
                matched_term    TEXT,
                state           TEXT NOT NULL,
                summary_text    TEXT,
                draft_text      TEXT,
                created_at      TIMESTAMPTZ NOT NULL,
                updated_at      TIMESTAMPTZ NOT NULL,
                UNIQUE(subscription_id, event_key)
            )
            """,
        """
            CREATE TABLE IF NOT EXISTS owner_notifications (
                id                TEXT PRIMARY KEY,
                subscription_id   TEXT REFERENCES event_subscriptions(id) ON DELETE SET NULL,
                scope_key         TEXT NOT NULL,
                recipient_id      INTEGER NOT NULL,
                dedup_key         TEXT NOT NULL UNIQUE,
                event_type        TEXT NOT NULL,
                title_ru          TEXT NOT NULL,
                body_ru           TEXT NOT NULL,
                state             TEXT NOT NULL,
                attempts          INTEGER NOT NULL DEFAULT 0,
                max_attempts      INTEGER NOT NULL DEFAULT 3,
                effect_dispatched BOOLEAN NOT NULL DEFAULT FALSE,
                expires_at        TIMESTAMPTZ,
                next_attempt_at   TIMESTAMPTZ,
                last_error        TEXT,
                created_at        TIMESTAMPTZ NOT NULL,
                updated_at        TIMESTAMPTZ NOT NULL,
                sent_at           TIMESTAMPTZ
            )
            """,
        "CREATE INDEX IF NOT EXISTS idx_pg_notif_state ON owner_notifications(state, next_attempt_at)",
    )

    return ((1, "initial postgresql parity schema (B17)", v1),)


POSTGRES_SCHEMA_VERSION: Final[int] = max(m[0] for m in render_postgres_migrations())
