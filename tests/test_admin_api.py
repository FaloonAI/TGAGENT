"""TDD tests for B15 Admin API (ADR-N08) and Russian-default localization."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from tgagent.config.settings import Settings
from tgagent.interfaces.admin import RuntimeAdmin
from tgagent.interfaces.admin_api import (
    AdminAPIConfig,
    AdminAPIContext,
    AdminAPIServer,
    AdminApprovalStore,
    AdminCredential,
    AdminSession,
    create_admin_asgi_app,
)
from tgagent.risk import PolicyDecision
from tgagent.scheduler.notifications import NotificationOutbox
from tgagent.security.consent import ConsentRecord, InMemoryConsentStore, Scope
from tgagent.security.permissions import PermissionEngine
from tgagent.security.revocation import RevocationManager
from tgagent.storage.models import (
    EventSubscription,
    NotificationState,
    OwnerNotification,
)
from tgagent.storage.sqlite import SQLiteStorage


async def _make_context(
    tmp_path: Path,
) -> tuple[SQLiteStorage, AdminAPIContext, AdminApprovalStore]:
    storage = SQLiteStorage(tmp_path / "admin_api.db")
    await storage.connect()
    settings = Settings()
    settings.llm.api_key = "sk-initial-secret-value"  # pragma: allowlist secret
    consent_store = InMemoryConsentStore()
    consent_store.grant(
        ConsentRecord(
            consent_id="consent-1",
            subject="owner-1",
            scope=Scope(chat_id="chat-1", purpose="notify"),
            purposes=frozenset({"notify"}),
            granted_at=datetime.now(UTC),
        )
    )
    permissions = PermissionEngine(settings.permissions, consent_store=consent_store)
    revocation = RevocationManager(
        consent_store=consent_store,
        tasks=storage.tasks,
        watches=storage.watches,
        memory=storage.memory,
    )
    approvals = AdminApprovalStore()
    approvals.add(
        approval_id="apr-1",
        method="telegram.send_message",
        target="chat-1",
        summary="Отправить тестовое сообщение",
    )
    outbox = NotificationOutbox(
        notifications=storage.notifications,
        subscriptions=storage.subscriptions,
    )
    admin = RuntimeAdmin(permissions=permissions, settings=settings)
    context = AdminAPIContext(
        storage=storage,
        settings=settings,
        admin=admin,
        permissions=permissions,
        consent_store=consent_store,
        revocation=revocation,
        outbox=outbox,
        approvals=approvals,
        status_provider=lambda: {"mode": "offline", "connected": False},
    )
    return storage, context, approvals


def _default_credentials() -> list[AdminCredential]:
    return [
        AdminCredential(
            token="tok-owner",  # pragma: allowlist secret
            actor_id="owner-1",
            role="owner",
            locale="ru",
        ),
        AdminCredential(
            token="tok-operator",  # pragma: allowlist secret
            actor_id="op-1",
            role="operator",
            locale="ru",
            allowed_scopes=("chat-1",),
        ),
        AdminCredential(
            token="tok-viewer",  # pragma: allowlist secret
            actor_id="view-1",
            role="viewer",
            locale="ru",
        ),
    ]


@pytest.mark.asyncio
async def test_admin_api_rejects_unauthenticated_and_invalid_config(tmp_path: Path) -> None:
    storage, context, _ = await _make_context(tmp_path)
    try:
        with pytest.raises(ValueError, match="loopback"):
            AdminAPIConfig(host="0.0.0.0")
        with pytest.raises(ValueError, match=r"(?i)wildcard"):
            AdminAPIConfig(allowed_origins=("*",))

        app = create_admin_asgi_app(
            AdminAPIConfig(allowed_origins=("http://127.0.0.1:5173",)),
            context,
            credentials=_default_credentials(),
        )
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://127.0.0.1:8420"
        ) as client:
            no_auth = await client.get("/api/v1/status")
            assert no_auth.status_code == 401
            payload = no_auth.json()
            assert payload["error"]["code"] == "auth_required"
            assert any("\u0430" <= ch.lower() <= "\u044f" for ch in payload["error"]["message"])
            assert "access-control-allow-origin" not in {k.lower() for k in no_auth.headers}

            bad_auth = await client.get(
                "/api/v1/status",
                headers={"Authorization": "Bearer wrong-token"},
            )
            assert bad_auth.status_code == 401
            assert bad_auth.json()["error"]["code"] == "invalid_credentials"

            mtproto = await client.post(
                "/api/v1/mtproto",
                headers={"Authorization": "Bearer tok-owner"},
                json={"method": "messages.SendMessage"},
            )
            assert mtproto.status_code == 404
            assert mtproto.json()["error"]["code"] == "unsupported_endpoint"
    finally:
        await storage.close()


@pytest.mark.asyncio
async def test_admin_api_rbac_csrf_and_scope_isolation(tmp_path: Path) -> None:
    storage, context, _ = await _make_context(tmp_path)
    try:
        session = AdminSession(
            session_id="sess-owner-1",
            actor_id="owner-1",
            role="owner",
            csrf_token="csrf-secret-123",  # pragma: allowlist secret
            locale="ru",
        )
        app = create_admin_asgi_app(
            AdminAPIConfig(allowed_origins=("http://127.0.0.1:5173",)),
            context,
            credentials=[
                *_default_credentials(),
                AdminCredential(
                    token="tok-bad-role",  # pragma: allowlist secret
                    actor_id="bad-1",
                    role="superadmin",  # type: ignore[arg-type]
                ),
            ],
            sessions=[session],
        )
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://127.0.0.1:8420"
        ) as client:
            # Invalid role is denied even with valid token.
            bad_role = await client.get(
                "/api/v1/status",
                headers={"Authorization": "Bearer tok-bad-role"},
            )
            assert bad_role.status_code == 403
            assert bad_role.json()["error"]["code"] == "invalid_role"

            # Viewer can read settings (with masked secrets) but cannot mutate.
            settings_resp = await client.get(
                "/api/v1/settings",
                headers={
                    "Authorization": "Bearer tok-viewer",
                    "Origin": "http://127.0.0.1:5173",
                },
            )
            assert settings_resp.status_code == 200
            assert (
                settings_resp.headers.get("access-control-allow-origin") == "http://127.0.0.1:5173"
            )
            assert "sk-initial-secret-value" not in settings_resp.text
            assert settings_resp.json()["llm"]["api_key_set"] is True

            viewer_mut = await client.post(
                "/api/v1/stop",
                headers={"Authorization": "Bearer tok-viewer"},
                json={},
            )
            assert viewer_mut.status_code == 403
            assert viewer_mut.json()["error"]["code"] == "forbidden"

            # Operator cannot revoke consent (owner-only) or touch out-of-scope chat.
            op_revoke = await client.post(
                "/api/v1/consent/consent-1/revoke",
                headers={"Authorization": "Bearer tok-operator"},
                json={},
            )
            assert op_revoke.status_code == 403
            assert op_revoke.json()["error"]["code"] == "forbidden"

            op_scope = await client.post(
                "/api/v1/subscriptions",
                headers={"Authorization": "Bearer tok-operator"},
                json={
                    "subscription_id": "sub-foreign",
                    "chat_id": 999,
                    "scope_key": "chat-other",
                    "consent_ref": "consent-1",
                },
            )
            assert op_scope.status_code == 403
            assert op_scope.json()["error"]["code"] == "invalid_scope"

            # Cookie session requires CSRF token for mutations.
            no_csrf = await client.post(
                "/api/v1/stop",
                headers={"Cookie": "tgagent_admin_session=sess-owner-1"},
                json={},
            )
            assert no_csrf.status_code == 403
            assert no_csrf.json()["error"]["code"] == "csrf_failed"

            with_csrf = await client.post(
                "/api/v1/stop",
                headers={
                    "Cookie": "tgagent_admin_session=sess-owner-1",
                    "X-CSRF-Token": "csrf-secret-123",
                },
                json={},
            )
            assert with_csrf.status_code == 200
            assert with_csrf.json()["stopped"] is True
    finally:
        await storage.close()


@pytest.mark.asyncio
async def test_admin_api_idempotency_secrets_policy_and_localization(tmp_path: Path) -> None:
    storage, context, _ = await _make_context(tmp_path)
    try:
        await storage.subscriptions.create(
            EventSubscription(
                id="sub-1",
                scope_key="chat-1",
                chat_id=1,
                consent_ref="consent-1",
                enabled=True,
            )
        )
        await storage.notifications.enqueue(
            OwnerNotification(
                id="notif-unknown-1",
                subscription_id="sub-1",
                scope_key="chat-1",
                recipient_id=100,
                dedup_key="dedup-u1",
                title_ru="Внимание",
                body_ru="Неизвестный исход",
                state=NotificationState.UNKNOWN_EFFECT,
                effect_dispatched=True,
                created_at=datetime.now(UTC) - timedelta(minutes=1),
            )
        )
        app = create_admin_asgi_app(
            AdminAPIConfig(),
            context,
            credentials=_default_credentials(),
        )
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://127.0.0.1:8420"
        ) as client:
            owner_h = {"Authorization": "Bearer tok-owner"}

            # Write-only secret update + role escalation rejected.
            esc = await client.patch(
                "/api/v1/settings",
                headers=owner_h,
                json={"role": "superadmin"},
            )
            assert esc.status_code == 403
            assert esc.json()["error"]["code"] == "forbidden"

            upd = await client.patch(
                "/api/v1/settings",
                headers=owner_h,
                json={"llm": {"api_key": "sk-new-secret-999"}, "locale": "ru"},
            )
            assert upd.status_code == 200
            assert "sk-new-secret-999" not in upd.text

            # Audit is redacted.
            audit = await client.get("/api/v1/audit", headers=owner_h)
            assert audit.status_code == 200
            assert "sk-new-secret-999" not in audit.text

            # Idempotent job creation.
            job_body = {
                "name": "daily-digest",
                "prompt": "Собери дайджест",
                "schedule_expr": "0 9 * * *",
                "chat_id": "chat-1",
            }
            j1 = await client.post(
                "/api/v1/jobs",
                headers={**owner_h, "Idempotency-Key": "idem-job-1"},
                json=job_body,
            )
            j2 = await client.post(
                "/api/v1/jobs",
                headers={**owner_h, "Idempotency-Key": "idem-job-1"},
                json=job_body,
            )
            assert j1.status_code == 201
            assert j2.status_code == 201
            assert j1.json()["job"]["task_id"] == j2.json()["job"]["task_id"]

            conflict = await client.post(
                "/api/v1/jobs",
                headers={**owner_h, "Idempotency-Key": "idem-job-1"},
                json={**job_body, "prompt": "Другое задание"},
            )
            assert conflict.status_code == 409
            assert conflict.json()["error"]["code"] == "idempotency_conflict"

            # Profile CRUD + localization check (ru default vs explicit en).
            prof = await client.put(
                "/api/v1/profiles/persona-1",
                headers=owner_h,
                json={"name": "Офисный профиль", "system_prompt": "Be polite", "locale": "ru"},
            )
            assert prof.status_code == 200
            assert any("\u0430" <= ch.lower() <= "\u044f" for ch in prof.json()["message"])

            # Reconcile unknown_effect notification.
            rec = await client.post(
                "/api/v1/notifications/notif-unknown-1/reconcile",
                headers={**owner_h, "X-Admin-Locale": "en"},
                json={"confirmed_sent": True},
            )
            assert rec.status_code == 200
            assert rec.json()["notification"]["state"] == "sent"
            assert "reconciled" in rec.json()["message"].lower()

            # Approval & policy enforcement regardless of UI.
            apr = await client.post(
                "/api/v1/approvals/apr-1/approve",
                headers=owner_h,
                json={"reason": "Подтверждено"},
            )
            assert apr.status_code == 200
            assert apr.json()["approval"]["status"] == "approved"

            assert context.permissions is not None
            context.permissions.settings.method_overrides["admin.consent.revoke"] = (
                PolicyDecision.DENY
            )
            denied_by_policy = await client.post(
                "/api/v1/consent/consent-1/revoke",
                headers=owner_h,
                json={},
            )
            assert denied_by_policy.status_code == 403
            assert denied_by_policy.json()["error"]["code"] == "policy_denied"

            context.permissions.settings.method_overrides["admin.consent.revoke"] = (
                PolicyDecision.ALLOW
            )
            revoked = await client.post(
                "/api/v1/consent/consent-1/revoke",
                headers=owner_h,
                json={},
            )
            assert revoked.status_code == 200
            assert revoked.json()["revocation"]["consent_revoked"] is True
    finally:
        await storage.close()


@pytest.mark.asyncio
async def test_admin_api_loopback_http_server(tmp_path: Path) -> None:
    storage, context, _ = await _make_context(tmp_path)
    server = AdminAPIServer(
        AdminAPIConfig(host="127.0.0.1", port=0),
        context,
        credentials=_default_credentials(),
    )
    await server.start()
    try:
        assert server.bound_port > 0
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{server.bound_port}") as client:
            unauth = await client.get("/api/v1/health")
            assert unauth.status_code == 401

            ok = await client.get(
                "/api/v1/health",
                headers={"Authorization": "Bearer tok-owner"},
            )
            assert ok.status_code == 200
            assert ok.json()["ok"] is True
    finally:
        await server.stop()
        await storage.close()


@pytest.mark.asyncio
async def test_admin_api_b16_read_endpoints(tmp_path: Path) -> None:
    storage, context, _ = await _make_context(tmp_path)
    await storage.subscriptions.create(
        EventSubscription(
            id="sub-1",
            scope_key="chat-1",
            chat_id=1,
            consent_ref="consent-1",
            enabled=True,
        )
    )
    await storage.subscriptions.create(
        EventSubscription(
            id="sub-2",
            scope_key="chat-2",
            chat_id=2,
            consent_ref="consent-1",
            enabled=True,
        )
    )
    await storage.notifications.enqueue(
        OwnerNotification(
            id="notif-b16-1",
            subscription_id="sub-1",
            scope_key="chat-1",
            recipient_id=1001,
            dedup_key="dedup-b16-1",
            title_ru="Уведомление 1",
            body_ru="Секретный токен tok-owner не должен утечь",
            state=NotificationState.UNKNOWN_EFFECT,
        )
    )
    await storage.notifications.enqueue(
        OwnerNotification(
            id="notif-b16-2",
            subscription_id="sub-2",
            scope_key="chat-2",
            recipient_id=1002,
            dedup_key="dedup-b16-2",
            title_ru="Уведомление 2",
            body_ru="Другой чат",
            state=NotificationState.PENDING,
        )
    )
    context.budget_provider = lambda: {
        "provider": "openai",
        "model": "gpt-4o-mini",
        "profiles": [{"profile_id": "default", "tokens_used": 120, "tokens_limit": 1000}],
        "totals": {"requests": 2, "tokens_used": 120, "tokens_limit": 1000},
    }
    router = create_admin_asgi_app(
        AdminAPIConfig(host="127.0.0.1"),
        context,
        credentials=_default_credentials(),
    )
    owner_h = {"Authorization": "Bearer tok-owner"}
    operator_h = {"Authorization": "Bearer tok-operator"}
    try:
        transport = httpx.ASGITransport(app=router)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            approvals = await client.get("/api/v1/approvals", headers=owner_h)
            assert approvals.status_code == 200
            assert approvals.json()["items"][0]["approval_id"] == "apr-1"

            consent = await client.get("/api/v1/consent", headers=owner_h)
            assert consent.status_code == 200
            assert consent.json()["items"][0]["consent_id"] == "consent-1"

            budgets = await client.get("/api/v1/budgets", headers=owner_h)
            assert budgets.status_code == 200
            assert budgets.json()["totals"]["tokens_used"] == 120

            memory = await client.get("/api/v1/memory", headers=owner_h)
            assert memory.status_code == 200
            assert "items" in memory.json()

            notifs = await client.get("/api/v1/notifications", headers=owner_h)
            assert notifs.status_code == 200
            items = notifs.json()["items"]
            n1 = next(n for n in items if n["id"] == "notif-b16-1")
            assert "tok-owner" not in n1["summary"]

            # Scope-restricted operator only sees allowed scope ("chat-1").
            scoped_notifs = await client.get("/api/v1/notifications", headers=operator_h)
            assert scoped_notifs.status_code == 200
            assert [n["id"] for n in scoped_notifs.json()["items"]] == ["notif-b16-1"]
    finally:
        await storage.close()
