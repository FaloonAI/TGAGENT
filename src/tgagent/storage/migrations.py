"""Versioned schema migrations.

Explicit, ordered, forward-only SQL. Each migration is a list of statements run
in a single transaction; ``PRAGMA user_version`` records how far the database
has come. Adding a migration means appending to :data:`MIGRATIONS` — never
editing an existing entry, because deployed databases have already run it.
"""

from __future__ import annotations

from typing import Final

Migration = tuple[int, str, tuple[str, ...]]

_V1: Final = (
    """
    CREATE TABLE conversations (
        id          TEXT PRIMARY KEY,
        title       TEXT NOT NULL DEFAULT '',
        created_at  TEXT NOT NULL,
        updated_at  TEXT NOT NULL,
        metadata    TEXT NOT NULL DEFAULT '{}'
    )
    """,
    "CREATE INDEX idx_conversations_updated ON conversations(updated_at DESC)",
    """
    CREATE TABLE messages (
        id              TEXT PRIMARY KEY,
        conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
        role            TEXT NOT NULL,
        content         TEXT NOT NULL,
        created_at      TEXT NOT NULL,
        token_estimate  INTEGER NOT NULL DEFAULT 0
    )
    """,
    # Indexed on conversation_id alone: SQLite stores the rowid as the index
    # key, so entries are already in insertion order within each conversation —
    # which is exactly the order get_messages() reads them in. (`rowid` cannot
    # appear in an index expression.)
    "CREATE INDEX idx_messages_conversation ON messages(conversation_id)",
    """
    CREATE TABLE memory_facts (
        id          TEXT PRIMARY KEY,
        key         TEXT NOT NULL UNIQUE,
        value       TEXT NOT NULL,
        category    TEXT NOT NULL DEFAULT 'general',
        source      TEXT NOT NULL DEFAULT 'agent',
        created_at  TEXT NOT NULL,
        updated_at  TEXT NOT NULL
    )
    """,
    "CREATE INDEX idx_memory_category ON memory_facts(category)",
    """
    CREATE TABLE scheduled_tasks (
        id           TEXT PRIMARY KEY,
        name         TEXT NOT NULL UNIQUE,
        prompt       TEXT NOT NULL,
        kind         TEXT NOT NULL,
        expression   TEXT NOT NULL,
        timezone     TEXT NOT NULL DEFAULT 'UTC',
        enabled      INTEGER NOT NULL DEFAULT 1,
        next_run_at  TEXT,
        last_run_at  TEXT,
        last_status  TEXT,
        last_error   TEXT,
        run_count    INTEGER NOT NULL DEFAULT 0,
        created_at   TEXT NOT NULL,
        metadata     TEXT NOT NULL DEFAULT '{}'
    )
    """,
    "CREATE INDEX idx_tasks_due ON scheduled_tasks(enabled, next_run_at)",
    """
    CREATE TABLE audit_log (
        id               TEXT PRIMARY KEY,
        run_id           TEXT NOT NULL,
        conversation_id  TEXT,
        timestamp        TEXT NOT NULL,
        method           TEXT NOT NULL,
        risk             TEXT NOT NULL,
        decision         TEXT NOT NULL,
        target           TEXT,
        argument_digest  TEXT NOT NULL DEFAULT '',
        argument_preview TEXT,
        succeeded        INTEGER NOT NULL DEFAULT 1,
        error            TEXT,
        duration_ms      REAL NOT NULL DEFAULT 0,
        origin           TEXT NOT NULL DEFAULT 'tool'
    )
    """,
    "CREATE INDEX idx_audit_run ON audit_log(run_id, timestamp)",
    "CREATE INDEX idx_audit_time ON audit_log(timestamp DESC)",
)

# The injection scanner's score for content a call returned. It used to be
# appended to `error`, which made every successful read of flagged content look
# like a failed call — and lost the number as data. It is a property of the
# content, not a failure, so it gets its own column.
_V2: Final = ("ALTER TABLE audit_log ADD COLUMN suspicion REAL NOT NULL DEFAULT 0",)

# Standing instructions to answer a chat on the owner's behalf. One per chat,
# enforced here rather than in code: two watches on the same chat would both fire
# on the same message, and "which one won" is not a question worth having.
_V3: Final = (
    """
    CREATE TABLE chat_watches (
        id              TEXT PRIMARY KEY,
        chat_id         INTEGER NOT NULL UNIQUE,
        chat_title      TEXT NOT NULL DEFAULT '',
        instruction     TEXT NOT NULL,
        senders         TEXT NOT NULL DEFAULT '[]',
        enabled         INTEGER NOT NULL DEFAULT 1,
        created_at      TEXT NOT NULL,
        expires_at      TEXT,
        max_replies     INTEGER NOT NULL DEFAULT 20,
        reply_count     INTEGER NOT NULL DEFAULT 0,
        last_reply_at   TEXT,
        stopped_because TEXT,
        metadata        TEXT NOT NULL DEFAULT '{}'
    )
    """,
    "CREATE INDEX idx_watches_enabled ON chat_watches(enabled)",
)

# Scoped memory v1: namespace isolation, provenance, TTL, quarantine for legacy
# unscoped facts, and bounded rolling chat/participant context (reference R02).
_V4: Final = (
    """
    CREATE TABLE memory_facts_v4 (
        id                TEXT PRIMARY KEY,
        key               TEXT NOT NULL,
        value             TEXT NOT NULL,
        category          TEXT NOT NULL DEFAULT 'general',
        source            TEXT NOT NULL DEFAULT 'agent',
        created_at        TEXT NOT NULL,
        updated_at        TEXT NOT NULL,
        scope_key         TEXT NOT NULL,
        profile_id        TEXT NOT NULL DEFAULT 'default',
        account_id        TEXT NOT NULL DEFAULT 'default',
        chat_id           TEXT,
        participant_id    TEXT,
        kind              TEXT NOT NULL DEFAULT 'fact',
        provenance_ref    TEXT NOT NULL DEFAULT '',
        consent_ref       TEXT,
        expires_at        TEXT,
        quarantined       INTEGER NOT NULL DEFAULT 0,
        embedding_version TEXT,
        UNIQUE(scope_key, key)
    )
    """,
    """
    INSERT INTO memory_facts_v4 (
        id, key, value, category, source, created_at, updated_at,
        scope_key, profile_id, account_id, chat_id, participant_id,
        kind, provenance_ref, consent_ref, expires_at, quarantined, embedding_version
    )
    SELECT
        id, key, value, category, source, created_at, updated_at,
        'quarantine:' || id, 'default', 'default', NULL, NULL,
        'fact', 'legacy_v3', NULL, NULL, 1, NULL
    FROM memory_facts
    """,
    "DROP TABLE memory_facts",
    "ALTER TABLE memory_facts_v4 RENAME TO memory_facts",
    "CREATE INDEX idx_memory_category ON memory_facts(category)",
    "CREATE INDEX idx_memory_scope ON memory_facts(scope_key, quarantined)",
    "CREATE INDEX idx_memory_chat ON memory_facts(account_id, chat_id, participant_id)",
    "CREATE INDEX idx_memory_expires ON memory_facts(expires_at)",
    """
    CREATE TABLE memory_context_entries (
        id              TEXT PRIMARY KEY,
        scope_key       TEXT NOT NULL,
        profile_id      TEXT NOT NULL DEFAULT 'default',
        account_id      TEXT NOT NULL DEFAULT 'default',
        chat_id         TEXT NOT NULL,
        participant_id  TEXT,
        dedup_key       TEXT NOT NULL,
        content         TEXT NOT NULL,
        provenance_ref  TEXT NOT NULL DEFAULT '',
        consent_ref     TEXT,
        created_at      TEXT NOT NULL,
        expires_at      TEXT,
        UNIQUE(scope_key, dedup_key)
    )
    """,
    "CREATE INDEX idx_context_scope_created ON memory_context_entries(scope_key, created_at)",
    "CREATE INDEX idx_context_chat ON memory_context_entries(account_id, chat_id, participant_id)",
    "CREATE INDEX idx_context_expires ON memory_context_entries(expires_at)",
)

# Semantic memory and RAG: versioned fact embeddings and source-linked
# controlled scope summaries (reference R03).
_V5: Final = (
    """
    CREATE TABLE memory_embeddings (
        fact_id           TEXT PRIMARY KEY
                          REFERENCES memory_facts(id) ON DELETE CASCADE,
        scope_key         TEXT NOT NULL,
        embedding_version TEXT NOT NULL,
        content_hash      TEXT NOT NULL,
        dimensions        INTEGER NOT NULL,
        vector_json       TEXT NOT NULL,
        updated_at        TEXT NOT NULL
    )
    """,
    "CREATE INDEX idx_embeddings_scope_ver ON memory_embeddings(scope_key, embedding_version)",
    """
    CREATE TABLE memory_summaries (
        id                  TEXT PRIMARY KEY,
        scope_key           TEXT NOT NULL UNIQUE,
        profile_id          TEXT NOT NULL DEFAULT 'default',
        account_id          TEXT NOT NULL DEFAULT 'default',
        chat_id             TEXT,
        participant_id      TEXT,
        summary_text        TEXT NOT NULL,
        source_fact_ids     TEXT NOT NULL DEFAULT '[]',
        source_consent_refs TEXT NOT NULL DEFAULT '[]',
        status              TEXT NOT NULL DEFAULT 'active',
        invalidation_reason TEXT,
        created_at          TEXT NOT NULL,
        updated_at          TEXT NOT NULL
    )
    """,
    "CREATE INDEX idx_summaries_status ON memory_summaries(status)",
    "CREATE INDEX idx_summaries_chat ON memory_summaries(account_id, chat_id, participant_id)",
)

_V6: Final = (
    """
    CREATE TABLE personas (
        persona_id            TEXT NOT NULL,
        version               INTEGER NOT NULL,
        name                  TEXT NOT NULL,
        role_description      TEXT NOT NULL DEFAULT '',
        style_rules           TEXT NOT NULL DEFAULT '',
        tone                  TEXT NOT NULL DEFAULT '',
        conversation_language TEXT NOT NULL DEFAULT 'ru',
        status                TEXT NOT NULL DEFAULT 'draft',
        created_by            TEXT NOT NULL DEFAULT 'owner',
        created_at            TEXT NOT NULL,
        updated_at            TEXT NOT NULL,
        PRIMARY KEY (persona_id, version)
    )
    """,
    """
    CREATE TABLE persona_assignments (
        scope_key        TEXT PRIMARY KEY,
        persona_id       TEXT NOT NULL,
        persona_version  INTEGER,
        override_style   TEXT,
        override_language TEXT,
        assigned_by      TEXT NOT NULL DEFAULT 'owner',
        assigned_at      TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE persona_examples (
        example_id      TEXT PRIMARY KEY,
        persona_id      TEXT NOT NULL,
        scope_key       TEXT NOT NULL,
        user_input      TEXT NOT NULL,
        assistant_reply TEXT NOT NULL,
        source          TEXT NOT NULL,
        consent_ref     TEXT,
        created_at      TEXT NOT NULL
    )
    """,
    "CREATE INDEX idx_persona_examples_scope ON persona_examples(persona_id, scope_key)",
)

_V7: tuple[str, ...] = (
    "ALTER TABLE scheduled_tasks ADD COLUMN owner TEXT NOT NULL DEFAULT 'owner'",
    "ALTER TABLE scheduled_tasks ADD COLUMN scope_key TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE scheduled_tasks ADD COLUMN revision INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE scheduled_tasks ADD COLUMN lease_owner TEXT",
    "ALTER TABLE scheduled_tasks ADD COLUMN lease_until TEXT",
    "ALTER TABLE scheduled_tasks ADD COLUMN attempt INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE scheduled_tasks ADD COLUMN max_attempts INTEGER NOT NULL DEFAULT 3",
    "ALTER TABLE scheduled_tasks ADD COLUMN idempotency_key TEXT",
    "ALTER TABLE scheduled_tasks ADD COLUMN effect_dispatched INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE scheduled_tasks ADD COLUMN cancelled_at TEXT",
    "ALTER TABLE scheduled_tasks ADD COLUMN cancelled_by TEXT",
    "ALTER TABLE scheduled_tasks ADD COLUMN expires_at TEXT",
    "ALTER TABLE scheduled_tasks ADD COLUMN consent_ref TEXT",
    "CREATE INDEX idx_tasks_lease ON scheduled_tasks(last_status, lease_until)",
    """
    CREATE TABLE task_runs (
        run_id            TEXT PRIMARY KEY,
        task_id           TEXT NOT NULL REFERENCES scheduled_tasks(id) ON DELETE CASCADE,
        idempotency_key   TEXT NOT NULL,
        attempt           INTEGER NOT NULL,
        lease_owner       TEXT NOT NULL,
        state             TEXT NOT NULL,
        effect_dispatched INTEGER NOT NULL DEFAULT 0,
        started_at        TEXT NOT NULL,
        finished_at       TEXT,
        error             TEXT,
        UNIQUE(task_id, idempotency_key)
    )
    """,
)

_V8: Final = (
    """
    CREATE TABLE event_subscriptions (
        id                TEXT PRIMARY KEY,
        scope_key         TEXT NOT NULL,
        account_id        TEXT NOT NULL DEFAULT 'default',
        chat_id           INTEGER NOT NULL,
        owner             TEXT NOT NULL DEFAULT 'owner',
        event_type        TEXT NOT NULL DEFAULT 'channel_post',
        filter_terms_json TEXT NOT NULL DEFAULT '[]',
        filter_enabled    INTEGER NOT NULL DEFAULT 1,
        enabled           INTEGER NOT NULL DEFAULT 0,
        cursor_message_id INTEGER NOT NULL DEFAULT 0,
        last_event_at     TEXT,
        expires_at        TEXT,
        quota_limit       INTEGER NOT NULL DEFAULT 50,
        quota_used        INTEGER NOT NULL DEFAULT 0,
        paused            INTEGER NOT NULL DEFAULT 0,
        pause_reason      TEXT,
        digest_mode       INTEGER NOT NULL DEFAULT 0,
        draft_allowed     INTEGER NOT NULL DEFAULT 0,
        consent_ref       TEXT,
        created_at        TEXT NOT NULL,
        updated_at        TEXT NOT NULL
    )
    """,
    "CREATE INDEX idx_event_subs_chat ON event_subscriptions(account_id, chat_id, event_type)",
    """
    CREATE TABLE subscription_events (
        id              TEXT PRIMARY KEY,
        subscription_id TEXT NOT NULL REFERENCES event_subscriptions(id) ON DELETE CASCADE,
        scope_key       TEXT NOT NULL,
        event_key       TEXT NOT NULL,
        message_id      INTEGER NOT NULL,
        matched_term    TEXT,
        state           TEXT NOT NULL,
        summary_text    TEXT,
        draft_text      TEXT,
        created_at      TEXT NOT NULL,
        updated_at      TEXT NOT NULL,
        UNIQUE(subscription_id, event_key)
    )
    """,
    "CREATE INDEX idx_sub_events_sub ON subscription_events(subscription_id, message_id)",
    """
    CREATE TABLE owner_notifications (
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
        effect_dispatched INTEGER NOT NULL DEFAULT 0,
        expires_at        TEXT,
        next_attempt_at   TEXT,
        last_error        TEXT,
        created_at        TEXT NOT NULL,
        updated_at        TEXT NOT NULL,
        sent_at           TEXT
    )
    """,
    "CREATE INDEX idx_owner_notif_state ON owner_notifications(state, next_attempt_at)",
)

_V9: Final = (
    "ALTER TABLE conversations ADD COLUMN account_id TEXT NOT NULL DEFAULT 'default'",
    "CREATE INDEX idx_conversations_account ON conversations(account_id, updated_at DESC)",
    "ALTER TABLE scheduled_tasks ADD COLUMN account_id TEXT NOT NULL DEFAULT 'default'",
    "CREATE INDEX idx_tasks_account ON scheduled_tasks(account_id, enabled, next_run_at)",
    """
    CREATE TABLE chat_watches_v9 (
        id              TEXT PRIMARY KEY,
        chat_id         INTEGER NOT NULL,
        account_id      TEXT NOT NULL DEFAULT 'default',
        chat_title      TEXT NOT NULL DEFAULT '',
        instruction     TEXT NOT NULL,
        senders         TEXT NOT NULL DEFAULT '[]',
        enabled         INTEGER NOT NULL DEFAULT 1,
        created_at      TEXT NOT NULL,
        expires_at      TEXT,
        max_replies     INTEGER NOT NULL DEFAULT 20,
        reply_count     INTEGER NOT NULL DEFAULT 0,
        last_reply_at   TEXT,
        stopped_because TEXT,
        metadata        TEXT NOT NULL DEFAULT '{}',
        UNIQUE(account_id, chat_id)
    )
    """,
    """
    INSERT INTO chat_watches_v9 (
        id, chat_id, account_id, chat_title, instruction, senders, enabled,
        created_at, expires_at, max_replies, reply_count, last_reply_at,
        stopped_because, metadata
    )
    SELECT
        id, chat_id, 'default', chat_title, instruction, senders, enabled,
        created_at, expires_at, max_replies, reply_count, last_reply_at,
        stopped_because, metadata
    FROM chat_watches
    """,
    "DROP TABLE chat_watches",
    "ALTER TABLE chat_watches_v9 RENAME TO chat_watches",
    "CREATE INDEX idx_watches_enabled ON chat_watches(enabled)",
    "CREATE INDEX idx_watches_account ON chat_watches(account_id, enabled)",
    "ALTER TABLE audit_log ADD COLUMN account_id TEXT NOT NULL DEFAULT 'default'",
    "CREATE INDEX idx_audit_account ON audit_log(account_id, timestamp DESC)",
)

#: ``(version, description, statements)``, applied in ascending order.
MIGRATIONS: Final[tuple[Migration, ...]] = (
    (1, "initial schema", _V1),
    (2, "record content suspicion on audit entries", _V2),
    (3, "chat watches for automatic replies", _V3),
    (4, "scoped memory v1 and rolling context", _V4),
    (5, "semantic memory embeddings and controlled summaries", _V5),
    (6, "versioned personas, scoped overrides, and authorized examples", _V6),
    (7, "durable tasks, leases, idempotency runs, and unknown_effect", _V7),
    (8, "scoped event subscriptions and durable owner outbox", _V8),
    (9, "partition conversations, tasks, watches, and audit by account_id", _V9),
)

SCHEMA_VERSION: Final[int] = max(m[0] for m in MIGRATIONS)
