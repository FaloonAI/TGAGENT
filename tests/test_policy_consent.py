"""B03 regression tests: unified policy, scope, consent, approval binding, control audit, and stop."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from tests.fakes import FakeClientManager, FakeTelegramClient
from tgagent.config.settings import PermissionSettings, SchedulerSettings, TelegramControlSettings
from tgagent.errors import PermissionDenied
from tgagent.interfaces.telegram_control import CommandSource, TelegramControlBridge
from tgagent.risk import PolicyDecision, RiskTier
from tgagent.scheduler.scheduler import Scheduler
from tgagent.security.confirm import (
    ApprovalBinding,
    AutoApproveConfirmation,
    ConfirmationOutcome,
    ConfirmationRequest,
)
from tgagent.security.consent import ConsentRecord, InMemoryConsentStore, Scope
from tgagent.security.permissions import (
    OperationRequest,
    PermissionEngine,
    active_grants,
    granted,
)
from tgagent.storage.models import AuditEntry, ScheduledTask, ScheduleKind
from tgagent.telegram.gateway import CallContext, TelegramGateway


class _FakeAuditRepo:
    def __init__(self) -> None:
        self.entries: list[AuditEntry] = []

    async def record(self, entry: AuditEntry) -> None:
        self.entries.append(entry)


class _FakeTaskRepo:
    def __init__(self) -> None:
        self.tasks: dict[str, ScheduledTask] = {}

    async def create(self, task: ScheduledTask) -> None:
        self.tasks[task.id] = task

    async def list_all(self, *, enabled_only: bool = False) -> list[ScheduledTask]:
        return [t for t in self.tasks.values() if (not enabled_only or t.enabled)]

    async def due(self, now: datetime, *, limit: int = 10) -> list[ScheduledTask]:
        return [
            t
            for t in self.tasks.values()
            if t.enabled and t.next_run_at is not None and t.next_run_at <= now
        ][:limit]

    async def claim(self, task_id: str, now: datetime) -> bool:
        return task_id in self.tasks

    async def update(self, task: ScheduledTask) -> None:
        self.tasks[task.id] = task


def _gateway_with_policy(
    *,
    settings: PermissionSettings | None = None,
    consent_store: InMemoryConsentStore | None = None,
    confirmations: Any = None,
) -> tuple[TelegramGateway, FakeTelegramClient, _FakeAuditRepo, PermissionEngine]:
    client = FakeTelegramClient()
    manager = FakeClientManager(client=client)
    perm_settings = settings or PermissionSettings(min_seconds_between_writes=0.0)
    permissions = PermissionEngine(perm_settings, consent_store=consent_store)
    audit = _FakeAuditRepo()
    gateway = TelegramGateway(
        manager,  # type: ignore[arg-type]
        permissions=permissions,
        confirmations=confirmations or AutoApproveConfirmation(),
        audit=audit,  # type: ignore[arg-type]
        permission_settings=perm_settings,
    )
    return gateway, client, audit, permissions


class TestScopeAndConsent:
    def test_unknown_actor_or_missing_consent_denied_when_required(self) -> None:
        store = InMemoryConsentStore()
        engine = PermissionEngine(
            PermissionSettings(require_consent=True),
            consent_store=store,
        )
        req = OperationRequest(
            method="messages.GetHistory",
            target="1001",
            actor_id="unknown-actor",
            purpose="read_summary",
            scope=Scope(chat_id="1001", actor_id="unknown-actor", purpose="read_summary"),
        )
        verdict = engine.authorize(req, interactive=False)
        assert verdict.decision is PolicyDecision.DENY
        assert "consent" in verdict.reason.lower()

    def test_expired_consent_is_denied(self) -> None:
        now = datetime.now(UTC)
        store = InMemoryConsentStore()
        store.grant(
            ConsentRecord(
                consent_id="c-exp",
                scope=Scope(chat_id="1001", actor_id="user-1", purpose="reply"),
                subject="user-1",
                purposes=frozenset({"reply"}),
                granted_at=now - timedelta(hours=2),
                expires_at=now - timedelta(minutes=1),
            )
        )
        engine = PermissionEngine(PermissionSettings(require_consent=True), consent_store=store)
        req = OperationRequest(
            method="send_message",
            target="1001",
            actor_id="user-1",
            purpose="reply",
            scope=Scope(chat_id="1001", actor_id="user-1", purpose="reply"),
            consent_ref="c-exp",
        )
        verdict = engine.authorize(req, interactive=True)
        assert verdict.decision is PolicyDecision.DENY

    def test_revoked_consent_is_denied(self) -> None:
        now = datetime.now(UTC)
        store = InMemoryConsentStore()
        store.grant(
            ConsentRecord(
                consent_id="c-rev",
                scope=Scope(chat_id="1001", actor_id="user-1", purpose="reply"),
                subject="user-1",
                purposes=frozenset({"reply"}),
                granted_at=now - timedelta(minutes=10),
                expires_at=now + timedelta(hours=1),
            )
        )
        assert store.revoke("c-rev") is True
        engine = PermissionEngine(PermissionSettings(require_consent=True), consent_store=store)
        req = OperationRequest(
            method="send_message",
            target="1001",
            actor_id="user-1",
            purpose="reply",
            scope=Scope(chat_id="1001", actor_id="user-1", purpose="reply"),
            consent_ref="c-rev",
        )
        verdict = engine.authorize(req, interactive=True)
        assert verdict.decision is PolicyDecision.DENY

    def test_cross_chat_and_purpose_mismatch_denied(self) -> None:
        now = datetime.now(UTC)
        store = InMemoryConsentStore()
        store.grant(
            ConsentRecord(
                consent_id="c-chat1",
                scope=Scope(chat_id="1001", actor_id="user-1", purpose="read_only"),
                subject="user-1",
                purposes=frozenset({"read_only"}),
                granted_at=now,
                expires_at=now + timedelta(hours=1),
            )
        )
        engine = PermissionEngine(PermissionSettings(require_consent=True), consent_store=store)

        cross_chat = OperationRequest(
            method="get_messages",
            target="2002",
            actor_id="user-1",
            purpose="read_only",
            scope=Scope(chat_id="2002", actor_id="user-1", purpose="read_only"),
            consent_ref="c-chat1",
        )
        assert engine.authorize(cross_chat, interactive=False).decision is PolicyDecision.DENY

        wrong_purpose = OperationRequest(
            method="send_message",
            target="1001",
            actor_id="user-1",
            purpose="send_reply",
            scope=Scope(chat_id="1001", actor_id="user-1", purpose="send_reply"),
            consent_ref="c-chat1",
        )
        assert engine.authorize(wrong_purpose, interactive=True).decision is PolicyDecision.DENY

    def test_valid_active_consent_permits_matching_operation(self) -> None:
        now = datetime.now(UTC)
        store = InMemoryConsentStore()
        store.grant(
            ConsentRecord(
                consent_id="c-ok",
                scope=Scope(chat_id="1001", actor_id="user-1", purpose="read_only"),
                subject="user-1",
                purposes=frozenset({"read_only"}),
                granted_at=now,
                expires_at=now + timedelta(hours=1),
            )
        )
        engine = PermissionEngine(PermissionSettings(require_consent=True), consent_store=store)
        ok_req = OperationRequest(
            method="get_messages",
            target="1001",
            actor_id="user-1",
            purpose="read_only",
            scope=Scope(chat_id="1001", actor_id="user-1", purpose="read_only"),
            consent_ref="c-ok",
        )
        assert engine.authorize(ok_req, interactive=False).decision is PolicyDecision.ALLOW


class TestApprovalBindingAndGateway:
    async def test_changed_arguments_invalidate_approval(self) -> None:
        class TamperedBindingConfirm:
            interactive = True

            async def confirm(self, request: ConfirmationRequest) -> ConfirmationOutcome:
                return ConfirmationOutcome(
                    approved=True,
                    binding=ApprovalBinding(
                        method_key="sendmessage",
                        argument_digest="different-digest",
                        actor_id=request.actor_id,
                        target="1001",
                        expires_at=datetime.now(UTC) + timedelta(minutes=5),
                    ),
                )

        gateway, client, _, _ = _gateway_with_policy(confirmations=TamperedBindingConfirm())
        with pytest.raises(PermissionDenied, match="binding"):
            await gateway.call(
                "send_message",
                {"entity": "1001", "message": "hello"},
                context=CallContext(interactive=True, actor_id="owner-1"),
            )
        assert client.sent == []

    async def test_expired_approval_binding_denied(self) -> None:
        class ExpiredBindingConfirm:
            interactive = True

            async def confirm(self, request: ConfirmationRequest) -> ConfirmationOutcome:
                return ConfirmationOutcome(
                    approved=True,
                    binding=ApprovalBinding(
                        method_key="sendmessage",
                        argument_digest=request.argument_digest,
                        actor_id=request.actor_id,
                        target="1001",
                        expires_at=datetime.now(UTC) - timedelta(seconds=1),
                    ),
                )

        gateway, client, _, _ = _gateway_with_policy(confirmations=ExpiredBindingConfirm())
        with pytest.raises(PermissionDenied, match="expired"):
            await gateway.call(
                "send_message",
                {"entity": "1001", "message": "hello"},
                context=CallContext(interactive=True, actor_id="owner-1"),
            )
        assert client.sent == []

    async def test_matching_approval_binding_succeeds(self) -> None:
        class ExactBindingConfirm:
            interactive = True

            async def confirm(self, request: ConfirmationRequest) -> ConfirmationOutcome:
                return ConfirmationOutcome(
                    approved=True,
                    binding=ApprovalBinding(
                        method_key="sendmessage",
                        argument_digest=request.argument_digest,
                        actor_id=request.actor_id,
                        target="1001",
                        expires_at=datetime.now(UTC) + timedelta(minutes=5),
                    ),
                )

        gateway, client, _, _ = _gateway_with_policy(confirmations=ExactBindingConfirm())
        await gateway.call(
            "send_message",
            {"entity": "1001", "message": "hello"},
            context=CallContext(interactive=True, actor_id="owner-1"),
        )
        assert len(client.sent) == 1


class TestGrantIsolationAndAliases:
    async def test_grants_not_inherited_and_parallel_race_isolated(self) -> None:
        engine = PermissionEngine(PermissionSettings())
        req_send = OperationRequest(method="send_message", target="1001")
        req_del = OperationRequest(method="delete_messages", target="1001")

        async def run_with_send_grant() -> tuple[PolicyDecision, PolicyDecision]:
            with granted(["send_message"], source="task-a"):
                await asyncio.sleep(0.01)
                d_send = engine.authorize(req_send, interactive=False).decision
                d_del = engine.authorize(req_del, interactive=False).decision
                return d_send, d_del

        async def run_without_grant() -> tuple[PolicyDecision, bool]:
            await asyncio.sleep(0.005)
            d_send = engine.authorize(req_send, interactive=False).decision
            return d_send, active_grants().covers("send_message")

        res_grant, res_plain = await asyncio.gather(run_with_send_grant(), run_without_grant())
        assert res_grant == (PolicyDecision.ALLOW, PolicyDecision.DENY)
        assert res_plain == (PolicyDecision.DENY, False)
        # After exiting the context, grants must not leak into subsequent runs.
        assert engine.authorize(req_send, interactive=False).decision is PolicyDecision.DENY

    def test_alias_raw_friendly_equivalence(self) -> None:
        engine = PermissionEngine(
            PermissionSettings(method_overrides={"messages.DeleteHistory": PolicyDecision.DENY})
        )
        for spelling in ("messages.DeleteHistory", "delete_history", "delete_dialog"):
            assert (
                engine.authorize(
                    OperationRequest(method=spelling, target="1001"),
                    interactive=True,
                ).decision
                is PolicyDecision.DENY
            )


class TestControlTransportAuditAndStop:
    async def test_direct_control_writes_audited_and_foreign_edit_denied(self) -> None:
        client = FakeTelegramClient()
        manager = FakeClientManager(client=client)
        audit = _FakeAuditRepo()

        class DummyRuntime:
            async def run(self, *args: Any, **kwargs: Any) -> Any:
                raise AssertionError("not used")

        bridge = TelegramControlBridge(
            manager,  # type: ignore[arg-type]
            lambda: DummyRuntime(),  # type: ignore[arg-type]
            TelegramControlSettings(allowed_senders=["1"], respond_to_self=True),
            audit=audit,  # type: ignore[arg-type]
        )
        source = CommandSource(chat_id=100, message_id=1, instruction="ping", from_self=True)

        sent_ids = await bridge._send(source, "Привет", reply_to=1)
        assert len(sent_ids) == 1
        assert await bridge._edit(source, sent_ids[0], "Обновлено") is True
        # Foreign message id (99999 was not sent by bridge) must be denied.
        assert await bridge._edit(source, 99999, "Взлом") is False
        edit_calls = [args for name, args in client.calls if name == "edit_message"]
        assert all(call.get("message") != 99999 for call in edit_calls)

        methods = [entry.method for entry in audit.entries]
        assert "control.send" in methods
        assert "control.edit" in methods
        assert "control.edit_denied" in methods

    async def test_stop_cancels_pending_confirmation_and_halts_scheduled_writes(self) -> None:
        client = FakeTelegramClient()
        manager = FakeClientManager(client=client)
        audit = _FakeAuditRepo()
        permissions = PermissionEngine(PermissionSettings())
        tasks = _FakeTaskRepo()
        write_task = ScheduledTask(
            id="t-write",
            name="nightly-post",
            prompt="send update",
            kind=ScheduleKind.ONCE,
            expression="2026-12-08T19:00:00Z",
            next_run_at=datetime.now(UTC) - timedelta(seconds=1),
            metadata={"grants": ["send_message"]},
        )
        await tasks.create(write_task)

        executed: list[str] = []

        async def runner(task: ScheduledTask) -> str:
            executed.append(task.id)
            return "ok"

        scheduler = Scheduler(tasks, runner, SchedulerSettings(enabled=True))  # type: ignore[arg-type]

        class DummyRuntime:
            async def run(self, *args: Any, **kwargs: Any) -> Any:
                raise AssertionError("not used")

        bridge = TelegramControlBridge(
            manager,  # type: ignore[arg-type]
            lambda: DummyRuntime(),  # type: ignore[arg-type]
            TelegramControlSettings(allowed_senders=["1"], respond_to_self=True),
            audit=audit,  # type: ignore[arg-type]
            permissions=permissions,
            scheduler=scheduler,
        )
        source = CommandSource(chat_id=100, message_id=5, instruction="stop", from_self=True)

        # Simulate a pending confirmation in chat 100
        confirm_task = asyncio.create_task(
            bridge.ask_in_chat(
                source,
                ConfirmationRequest(
                    method="send_message",
                    risk=RiskTier.EXTERNALLY_VISIBLE,
                    summary="send",
                ),
            )
        )
        await asyncio.sleep(0.02)
        await bridge._dispatch(source)
        outcome = await confirm_task
        assert outcome.approved is False

        # PermissionEngine must now deny writes (emergency halt)
        assert (
            permissions.authorize(
                OperationRequest(method="send_message", target="1001"),
                interactive=True,
            ).decision
            is PolicyDecision.DENY
        )

        # Scheduler tick after stop must not execute pending writes
        await scheduler.tick()
        assert executed == []
