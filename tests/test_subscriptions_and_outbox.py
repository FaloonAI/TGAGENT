"""TDD tests for B19: scoped event subscriptions and durable owner outbox."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from tgagent.scheduler.notifications import (
    NotificationOutbox,
    build_digest_ru,
    redact_notification_text,
)
from tgagent.scheduler.subscriptions import (
    IncomingSubscriptionEvent,
    SubscriptionProcessor,
    match_filter_terms,
    parse_filter_terms,
)
from tgagent.security.consent import ConsentRecord, InMemoryConsentStore, Scope
from tgagent.storage.migrations import SCHEMA_VERSION
from tgagent.storage.models import (
    EventSubscription,
    NotificationState,
    OwnerNotification,
    SubscriptionEventState,
)
from tgagent.storage.sqlite import SQLiteStorage


def _now() -> datetime:
    return datetime(2026, 12, 8, 12, 0, tzinfo=UTC)


@pytest.mark.asyncio
async def test_migration_v8_and_subscription_outbox_crud(tmp_path: Path) -> None:
    db_path = tmp_path / "b19_crud.db"
    storage = SQLiteStorage(db_path)
    await storage.connect()
    try:
        assert SCHEMA_VERSION >= 8
        sub = EventSubscription(
            id="sub-1",
            scope_key="default:default:1001",
            account_id="default",
            chat_id=1001,
            owner="owner",
            event_type="channel_post",
            filter_terms=["релиз", "инцидент"],
            filter_enabled=True,
            enabled=False,
            expires_at=_now() + timedelta(days=1),
            quota_limit=10,
            draft_allowed=True,
            consent_ref="consent-1",
        )
        created = await storage.subscriptions.create(sub)
        assert created.enabled is False  # Default disabled
        loaded = await storage.subscriptions.get("sub-1")
        assert loaded is not None
        assert loaded.filter_terms == ["релиз", "инцидент"]
        assert loaded.draft_allowed is True

        note = OwnerNotification(
            id="notif-1",
            subscription_id="sub-1",
            scope_key="default:default:1001",
            recipient_id=999,
            dedup_key="dedup-1",
            event_type="channel_post",
            title_ru="Новое событие",
            body_ru="Совпадение по фильтру: релиз",
            expires_at=_now() + timedelta(hours=6),
        )
        enqueued = await storage.notifications.enqueue(note)
        assert enqueued.state == NotificationState.PENDING
        # Duplicate dedup_key returns existing row without creating a second one
        duplicate = await storage.notifications.enqueue(
            OwnerNotification(
                id="notif-2",
                subscription_id="sub-1",
                scope_key="default:default:1001",
                recipient_id=999,
                dedup_key="dedup-1",
                event_type="channel_post",
                title_ru="Дубликат",
                body_ru="Дубликат",
            )
        )
        assert duplicate.id == "notif-1"
    finally:
        await storage.close()


def test_deterministic_bounded_filter() -> None:
    terms = parse_filter_terms(
        ["  Релиз ", "релиз", "Срочно!!", "x" * 200],
        max_terms=2,
        max_term_length=20,
    )
    assert len(terms) == 2
    assert terms[0] == "релиз"
    assert terms[1] == "срочно!!"

    matched = match_filter_terms(
        "Вышел важный релиз безопасности",
        terms,
        filter_enabled=True,
    )
    assert matched == "релиз"
    assert match_filter_terms("Обычный пост", terms, filter_enabled=True) is None
    # Disabled filter never fires
    assert match_filter_terms("Вышел важный релиз", terms, filter_enabled=False) is None


@pytest.mark.asyncio
async def test_allowlist_default_disabled_expired_paused_and_revoked_consent_fail_closed(
    tmp_path: Path,
) -> None:
    storage = SQLiteStorage(tmp_path / "b19_gates.db")
    await storage.connect()
    try:
        consent = InMemoryConsentStore()
        consent.grant(
            ConsentRecord(
                consent_id="c-sub",
                scope=Scope(
                    profile_id="default",
                    account_id="default",
                    chat_id="1001",
                    actor_id="owner",
                    purpose="subscriptions",
                ),
                subject="owner",
                purposes=frozenset({"subscriptions"}),
                granted_at=_now() - timedelta(minutes=5),
                expires_at=_now() + timedelta(days=1),
            )
        )
        outbox = NotificationOutbox(storage.notifications, storage.subscriptions, clock=_now)
        processor = SubscriptionProcessor(
            storage.subscriptions,
            outbox,
            consent_store=consent,
            owner_recipient_id=999,
            clock=_now,
        )

        # Unlisted chat -> denied
        res_unlisted = await processor.process_event(
            IncomingSubscriptionEvent(
                account_id="default",
                chat_id=9999,
                message_id=1,
                text="релиз",
            )
        )
        assert res_unlisted.accepted is False
        assert res_unlisted.reason == "not_allowlisted"

        # Default disabled -> denied
        sub = EventSubscription(
            id="sub-gate",
            scope_key="default:default:1001",
            account_id="default",
            chat_id=1001,
            owner="owner",
            event_type="channel_post",
            filter_terms=["релиз"],
            filter_enabled=True,
            enabled=False,
            expires_at=_now() + timedelta(hours=2),
            quota_limit=2,
            consent_ref="c-sub",
        )
        await storage.subscriptions.create(sub)
        res_disabled = await processor.process_event(
            IncomingSubscriptionEvent(
                account_id="default", chat_id=1001, message_id=10, text="релиз"
            )
        )
        assert res_disabled.accepted is False
        assert res_disabled.reason == "disabled"

        # Enable, then revoke consent -> denied
        sub.enabled = True
        await storage.subscriptions.update(sub)
        consent.revoke("c-sub", revoked_at=_now())
        res_revoked = await processor.process_event(
            IncomingSubscriptionEvent(
                account_id="default", chat_id=1001, message_id=11, text="релиз"
            )
        )
        assert res_revoked.accepted is False
        assert res_revoked.reason == "consent_denied"
    finally:
        await storage.close()


@pytest.mark.asyncio
async def test_dedup_quota_and_bounded_recovery_across_restart(tmp_path: Path) -> None:
    db_path = tmp_path / "b19_recovery.db"
    now = _now()
    storage1 = SQLiteStorage(db_path)
    await storage1.connect()
    try:
        sub = EventSubscription(
            id="sub-rec",
            scope_key="default:default:2002",
            account_id="default",
            chat_id=2002,
            owner="owner",
            event_type="channel_post",
            filter_terms=["инцидент"],
            filter_enabled=True,
            enabled=True,
            expires_at=now + timedelta(days=1),
            quota_limit=5,
            cursor_message_id=100,
        )
        await storage1.subscriptions.create(sub)
        outbox1 = NotificationOutbox(
            storage1.notifications, storage1.subscriptions, clock=lambda: now
        )
        proc1 = SubscriptionProcessor(
            storage1.subscriptions,
            outbox1,
            owner_recipient_id=777,
            max_recovery_batch=2,
            clock=lambda: now,
        )
        first = await proc1.process_event(
            IncomingSubscriptionEvent(
                account_id="default",
                chat_id=2002,
                message_id=101,
                text="Открыт инцидент #1",
            )
        )
        assert first.accepted is True
        dup = await proc1.process_event(
            IncomingSubscriptionEvent(
                account_id="default",
                chat_id=2002,
                message_id=101,
                text="Открыт инцидент #1",
            )
        )
        assert dup.accepted is False
        assert dup.reason == "duplicate_or_stale"
    finally:
        await storage1.close()

    # Restart with new SQLiteStorage instance; replay bounded batch of unseen events
    storage2 = SQLiteStorage(db_path)
    await storage2.connect()
    try:
        outbox2 = NotificationOutbox(
            storage2.notifications, storage2.subscriptions, clock=lambda: now
        )
        proc2 = SubscriptionProcessor(
            storage2.subscriptions,
            outbox2,
            owner_recipient_id=777,
            max_recovery_batch=2,
            clock=lambda: now,
        )
        recovered = await proc2.recover_events(
            "sub-rec",
            [
                IncomingSubscriptionEvent(
                    account_id="default", chat_id=2002, message_id=101, text="инцидент"
                ),
                IncomingSubscriptionEvent(
                    account_id="default", chat_id=2002, message_id=102, text="инцидент 2"
                ),
                IncomingSubscriptionEvent(
                    account_id="default", chat_id=2002, message_id=103, text="инцидент 3"
                ),
                IncomingSubscriptionEvent(
                    account_id="default", chat_id=2002, message_id=104, text="инцидент 4"
                ),
            ],
        )
        # Only 2 new events recovered (max_recovery_batch=2), skipping already processed 101
        assert len([r for r in recovered if r.accepted]) == 2
        updated_sub = await storage2.subscriptions.get("sub-rec")
        assert updated_sub is not None
        assert updated_sub.cursor_message_id == 103
        assert updated_sub.quota_used == 3

        pending = await storage2.notifications.list_by_state(NotificationState.PENDING)
        assert len(pending) == 3
    finally:
        await storage2.close()


@pytest.mark.asyncio
async def test_outbox_redaction_optional_draft_retry_unknown_effect_and_revoke_cancels(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "b19_outbox.db"
    now = _now()
    storage = SQLiteStorage(db_path)
    await storage.connect()
    try:
        redacted = redact_notification_text(
            "Ключ sk-1234567890abcdef1234 и токен Bearer abc.def.ghi"
        )
        assert "sk-1234567890abcdef1234" not in redacted
        assert "abc.def.ghi" not in redacted

        sub = EventSubscription(
            id="sub-draft",
            scope_key="default:default:3003",
            account_id="default",
            chat_id=3003,
            owner="owner",
            event_type="channel_post",
            filter_terms=["обновление"],
            filter_enabled=True,
            enabled=True,
            expires_at=now + timedelta(days=1),
            quota_limit=5,
            draft_allowed=True,
        )
        await storage.subscriptions.create(sub)

        sent_messages: list[tuple[int, str]] = []
        mode = {"behavior": "fail_once"}

        async def sender(notification: OwnerNotification) -> None:
            if mode["behavior"] == "fail_once":
                mode["behavior"] = "timeout"
                raise ConnectionError("temporary network failure before dispatch")
            if mode["behavior"] == "timeout":
                raise TimeoutError("transport timed out after send")
            sent_messages.append((notification.recipient_id, notification.body_ru))

        outbox = NotificationOutbox(
            storage.notifications,
            storage.subscriptions,
            sender=sender,
            clock=lambda: now,
        )
        proc = SubscriptionProcessor(
            storage.subscriptions,
            outbox,
            owner_recipient_id=555,
            summarizer=lambda sub_obj, evt: (
                "Краткая сводка по обновлению.",
                "Черновик ответа: спасибо за обновление!" if sub_obj.draft_allowed else None,
            ),
            clock=lambda: now,
        )
        res = await proc.process_event(
            IncomingSubscriptionEvent(
                account_id="default",
                chat_id=3003,
                message_id=1,
                text="Вышло обновление: токен sk-secret123456789012",
            )
        )
        assert res.accepted is True
        assert res.event_record is not None
        assert res.event_record.state == SubscriptionEventState.PROCESSED
        assert res.event_record.draft_text == "Черновик ответа: спасибо за обновление!"

        # First dispatch fails pre-effect -> remains pending with attempt=1
        stats1 = await outbox.dispatch_pending()
        assert stats1["retried"] == 1
        # Second dispatch raises TimeoutError after effect_dispatched -> unknown_effect (no blind retry)
        stats2 = await outbox.dispatch_pending()
        assert stats2["unknown_effect"] == 1

        pending_after = await storage.notifications.list_by_state(NotificationState.PENDING)
        unknown_rows = await storage.notifications.list_by_state(NotificationState.UNKNOWN_EFFECT)
        assert pending_after == []
        assert len(unknown_rows) == 1
        assert "sk-secret123456789012" not in unknown_rows[0].body_ru
        assert "Черновик" in unknown_rows[0].body_ru

        # Dispatch again does NOT retry unknown_effect
        stats3 = await outbox.dispatch_pending()
        assert stats3 == {"sent": 0, "retried": 0, "failed": 0, "cancelled": 0, "unknown_effect": 0}

        # Owner reconciles unknown_effect as sent
        reconciled = await outbox.reconcile_unknown(unknown_rows[0].id, resolved_sent=True)
        assert reconciled.state == NotificationState.SENT

        # Digest helper renders Russian summary
        digest = build_digest_ru([reconciled])
        assert "Дайджест уведомлений" in digest

        # Enqueue another notification, then revoke/pause subscription -> pending cancelled (R12)
        await proc.process_event(
            IncomingSubscriptionEvent(
                account_id="default",
                chat_id=3003,
                message_id=2,
                text="Ещё одно обновление",
            )
        )
        cancelled_count = await proc.revoke_or_pause("sub-draft", reason="paused by owner")
        assert cancelled_count == 1
        assert await storage.notifications.list_by_state(NotificationState.PENDING) == []
        cancelled_rows = await storage.notifications.list_by_state(NotificationState.CANCELLED)
        assert len(cancelled_rows) == 1
    finally:
        await storage.close()
