"""TDD tests for multi-account isolation, session locks, bounded reconnect, and admin control (ADR-0008)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from tgagent.config.settings import (
    AccountProfileConfig,
    PermissionSettings,
    Settings,
    TelegramSettings,
)
from tgagent.errors import AccountLockError, AccountPausedError, PermissionDenied
from tgagent.interfaces.admin_api import (
    AdminAPIConfig,
    AdminAPIContext,
    AdminCredential,
    create_admin_asgi_app,
)
from tgagent.risk import PolicyDecision
from tgagent.security.consent import ConsentRecord, InMemoryConsentStore, Scope
from tgagent.security.permissions import OperationRequest, PermissionEngine
from tgagent.storage.models import ScheduledTask, ScheduleKind
from tgagent.storage.sqlite import SQLiteStorage
from tgagent.telegram.accounts import (
    AccountConnectionStatus,
    AccountLifecycleManager,
    ReconnectPolicy,
)
from tgagent.telegram.locks import AccountSessionLock


def test_account_profiles_isolate_directories_and_reject_shared_sessions(tmp_path: Path) -> None:
    s = Settings(
        data_dir=tmp_path,
        active_account="work",
        accounts={
            "work": AccountProfileConfig(
                account_id="work",
                telegram=TelegramSettings(api_id=101, api_hash="hash-work", phone="+15550000001"),
                model_profile="work-model",
                persona_id="formal",
                max_outbound_per_run=5,
            ),
            "personal": AccountProfileConfig(
                account_id="personal",
                telegram=TelegramSettings(api_id=102, api_hash="hash-pers", phone="+15550000002"),
                model_profile="personal-model",
                persona_id="casual",
                max_outbound_per_run=2,
            ),
        },
    )
    work = s.resolve_account("work")
    personal = s.resolve_account("personal")
    assert work.data_dir == (tmp_path / "accounts" / "work").resolve()
    assert personal.data_dir == (tmp_path / "accounts" / "personal").resolve()
    assert work.session_path != personal.session_path
    assert work.lock_path != personal.lock_path
    assert work.telegram.api_id != personal.telegram.api_id

    shared_dir = tmp_path / "shared_sessions"
    with pytest.raises(ValueError, match="same session path"):
        Settings(
            data_dir=tmp_path,
            accounts={
                "a": AccountProfileConfig(
                    account_id="a",
                    telegram=TelegramSettings(session_dir=shared_dir, session_name="same"),
                ),
                "b": AccountProfileConfig(
                    account_id="b",
                    telegram=TelegramSettings(session_dir=shared_dir, session_name="same"),
                ),
            },
        )


def test_account_session_lock_prevents_concurrent_open(tmp_path: Path) -> None:
    lock_file = tmp_path / ".work.lock"
    lock1 = AccountSessionLock(lock_file, account_id="work")
    lock2 = AccountSessionLock(lock_file, account_id="work")

    lock1.acquire()
    try:
        with pytest.raises(AccountLockError):
            lock2.acquire()
    finally:
        lock1.release()

    lock2.acquire()
    lock2.release()


def test_reconnect_policy_is_bounded_and_honors_flood_wait_without_evasion() -> None:
    policy = ReconnectPolicy(
        base_delay_seconds=2.0,
        max_delay_seconds=30.0,
        max_attempts=3,
    )
    assert policy.compute_delay(attempt=1) == 2.0
    assert policy.compute_delay(attempt=2) == 4.0
    assert policy.compute_delay(attempt=5) == 30.0
    # Strict platform cooldown compliance: FLOOD_WAIT=120 never gets shortened or evaded.
    assert policy.compute_delay(attempt=1, retry_after=120.0) >= 120.0


async def test_multi_account_lifecycle_isolation_quotas_leases_and_fail_closed_pause(
    tmp_path: Path,
) -> None:
    storage = SQLiteStorage(tmp_path / "multi.db")
    await storage.connect()
    consent = InMemoryConsentStore()
    now = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
    consent.grant(
        ConsentRecord(
            consent_id="c-a",
            scope=Scope(account_id="acc-a", chat_id="100", purpose="outbound"),
            subject="acc-a",
            purposes=frozenset({"outbound"}),
            granted_at=now - timedelta(minutes=1),
            expires_at=now + timedelta(hours=1),
        )
    )
    settings = Settings(
        data_dir=tmp_path,
        permissions=PermissionSettings(non_interactive_decision=PolicyDecision.ALLOW),
        accounts={
            "acc-a": AccountProfileConfig(
                account_id="acc-a",
                telegram=TelegramSettings(api_id=11, api_hash="secret-a"),
                max_outbound_per_run=1,
                max_recovery_attempts=2,
            ),
            "acc-b": AccountProfileConfig(
                account_id="acc-b",
                telegram=TelegramSettings(api_id=22, api_hash="secret-b"),
                max_outbound_per_run=2,
                max_recovery_attempts=2,
            ),
        },
    )

    manager = AccountLifecycleManager(
        settings=settings,
        storage=storage,
        consent_store=consent,
        instance_prefix="host-1",
    )
    await manager.start_account("acc-a")
    await manager.start_account("acc-b")

    # Distinct lease owners per account and distinct quota tracking.
    handle_a = manager.get_handle("acc-a")
    handle_b = manager.get_handle("acc-b")
    assert handle_a.lease_owner == "host-1:acc-a"
    assert handle_b.lease_owner == "host-1:acc-b"

    await storage.tasks.create(
        ScheduledTask(
            id="task-a",
            name="task-for-a",
            prompt="ping",
            kind=ScheduleKind.ONCE,
            expression=(now - timedelta(seconds=1)).isoformat(),
            account_id="acc-a",
            scope_key="account=acc-a",
            next_run_at=now - timedelta(seconds=1),
            created_at=now,
        )
    )
    await storage.tasks.create(
        ScheduledTask(
            id="task-b",
            name="task-for-b",
            prompt="ping",
            kind=ScheduleKind.ONCE,
            expression=(now - timedelta(seconds=1)).isoformat(),
            account_id="acc-b",
            scope_key="account=acc-b",
            next_run_at=now - timedelta(seconds=1),
            created_at=now,
        )
    )

    # First outbound on acc-a succeeds; second exceeds acc-a's per-run quota (1), while acc-b stays untouched.
    await manager.authorize_outbound(
        "acc-a",
        OperationRequest(method="messages.SendMessage", target="100"),
        now=now,
    )
    with pytest.raises(PermissionDenied):
        await manager.authorize_outbound(
            "acc-a",
            OperationRequest(method="messages.SendMessage", target="100"),
            now=now,
        )
    await manager.authorize_outbound(
        "acc-b",
        OperationRequest(method="messages.SendMessage", target="200"),
        now=now,
    )

    # Pausing acc-a cancels queued tasks for acc-a (R12) and blocks dispatch, while acc-b remains healthy.
    paused = await manager.pause_account("acc-a", reason="operator pause", actor="owner", now=now)
    assert paused.manual_pause is True
    assert paused.status == AccountConnectionStatus.PAUSED
    with pytest.raises(AccountPausedError):
        await manager.authorize_outbound(
            "acc-a",
            OperationRequest(method="messages.SendMessage", target="100"),
            now=now,
        )
    task_a_after = await storage.tasks.get("task-a")
    task_b_after = await storage.tasks.get("task-b")
    assert task_a_after is not None and task_a_after.enabled is False
    assert task_b_after is not None and task_b_after.enabled is True
    assert manager.get_handle("acc-b").status == AccountConnectionStatus.HEALTHY

    # Reconnect degradation reaches FAILED after max_recovery_attempts and honors FLOOD_WAIT cooldown.
    delay_1 = manager.record_reconnect_failure(
        "acc-b", retry_after=45.0, error="FLOOD_WAIT_45", now=now
    )
    assert delay_1 >= 45.0
    assert manager.get_handle("acc-b").status == AccountConnectionStatus.DEGRADED
    manager.record_reconnect_failure("acc-b", error="network", now=now + timedelta(seconds=50))
    assert manager.get_handle("acc-b").status == AccountConnectionStatus.FAILED

    await manager.stop_all()
    await storage.close()


async def test_admin_api_accounts_endpoints_respect_rbac_mask_secrets_and_russian_default(
    tmp_path: Path,
) -> None:
    storage = SQLiteStorage(tmp_path / "api.db")
    await storage.connect()
    settings = Settings(
        data_dir=tmp_path,
        permissions=PermissionSettings(non_interactive_decision=PolicyDecision.ALLOW),
        accounts={
            "work": AccountProfileConfig(
                account_id="work",
                telegram=TelegramSettings(
                    api_id=33, api_hash="top-secret-hash", phone="+15551112233"
                ),
            )
        },
    )
    manager = AccountLifecycleManager(settings=settings, storage=storage)
    await manager.start_account("work")

    ctx = AdminAPIContext(
        settings=settings,
        storage=storage,
        permissions=PermissionEngine(settings.permissions),
        account_manager=manager,
    )
    asgi_app = create_admin_asgi_app(
        AdminAPIConfig(),
        ctx,
        credentials=[
            AdminCredential(token="owner-tok", actor_id="owner", role="owner"),
            AdminCredential(token="viewer-tok", actor_id="viewer", role="viewer"),
        ],
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=asgi_app), base_url="http://127.0.0.1"
    ) as client:
        resp = await client.get(
            "/api/v1/accounts",
            headers={"Authorization": "Bearer owner-tok"},
        )
        assert resp.status_code == 200
        assert "top-secret-hash" not in resp.text
        assert '"account_id": "work"' in resp.text or '"account_id":"work"' in resp.text

        # Viewer cannot pause account.
        resp_v = await client.post(
            "/api/v1/accounts/work/pause",
            headers={"Authorization": "Bearer viewer-tok"},
            json={"reason": "test"},
        )
        assert resp_v.status_code == 403

        # Owner can pause account with Russian localized confirmation.
        resp_o = await client.post(
            "/api/v1/accounts/work/pause",
            headers={"Authorization": "Bearer owner-tok", "Idempotency-Key": "k1"},
            json={"reason": "техобслуживание"},
        )
        assert resp_o.status_code == 200
        assert "приостановлен" in resp_o.text.casefold()

        # Owner can assign persona override and resume account.
        resp_p = await client.patch(
            "/api/v1/accounts/work",
            headers={"Authorization": "Bearer owner-tok"},
            json={"persona_id": "concise-ru"},
        )
        assert resp_p.status_code == 200
        assert resp_p.json()["account"]["persona_id"] == "concise-ru"

        resp_r = await client.post(
            "/api/v1/accounts/work/resume",
            headers={"Authorization": "Bearer owner-tok"},
        )
        assert resp_r.status_code == 200
        assert resp_r.json()["account"]["manual_pause"] is False

    await manager.stop_all()
    await storage.close()


def test_cli_accounts_and_storage_portability_commands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from typer.testing import CliRunner

    from tgagent.interfaces.cli import app

    monkeypatch.setenv("TGAGENT_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("TGAGENT_ACTIVE_ACCOUNT", raising=False)
    runner = CliRunner()

    res_list = runner.invoke(app, ["accounts", "list"])
    assert res_list.exit_code == 0

    snap_file = tmp_path / "cli-snap.json"
    res_exp = runner.invoke(app, ["--account", "work", "storage", "export", str(snap_file)])
    assert res_exp.exit_code == 0
    assert snap_file.exists()

    res_imp = runner.invoke(app, ["--account", "work", "storage", "import", str(snap_file)])
    assert res_imp.exit_code == 0
    rb_files = list((tmp_path / "accounts" / "work" / "rollback").glob("*.json"))
    assert len(rb_files) == 1

    res_rb = runner.invoke(app, ["--account", "work", "storage", "rollback", str(rb_files[0])])
    assert res_rb.exit_code == 0
