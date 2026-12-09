"""Offline integration tests for B23 Admin API endpoints (policy, plugins, logs, memory, personas)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest

from tgagent.config.settings import Settings
from tgagent.interfaces.admin import RuntimeAdmin
from tgagent.interfaces.admin_api import (
    AdminAPIConfig,
    AdminAPIContext,
    AdminCredential,
    create_admin_asgi_app,
)
from tgagent.persona.models import PersonaProfile, PersonaStatus
from tgagent.security.permissions import PermissionEngine
from tgagent.storage.models import AuditEntry, MemoryFact, MemoryScope
from tgagent.storage.sqlite import SQLiteStorage


def _creds() -> list[AdminCredential]:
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
        ),
        AdminCredential(
            token="tok-viewer",  # pragma: allowlist secret
            actor_id="viewer-1",
            role="viewer",
            locale="ru",
        ),
    ]


async def _build_app(tmp_path: Path) -> tuple[Any, SQLiteStorage]:
    settings = Settings()
    settings.data_dir = tmp_path / "data"
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    storage = SQLiteStorage(tmp_path / "b23.db")
    await storage.connect()
    permissions = PermissionEngine(settings.permissions)
    admin = RuntimeAdmin(
        settings=settings,
        permissions=permissions,
        memory=storage.memory,
        personas=storage.personas,
    )
    app = create_admin_asgi_app(
        AdminAPIConfig(host="127.0.0.1", port=0),
        AdminAPIContext(
            storage=storage,
            settings=settings,
            admin=admin,
            permissions=permissions,
            status_provider=lambda: {
                "mode": "offline",
                "connected": False,
                "components": [{"name": "telegram", "status": "offline"}],
            },
        ),
        credentials=_creds(),
    )
    return app, storage


@pytest.mark.asyncio
async def test_policy_endpoints_and_rbac(tmp_path: Path) -> None:
    app, storage = await _build_app(tmp_path)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            get_resp = await client.get(
                "/api/v1/policy", headers={"Authorization": "Bearer tok-viewer"}
            )
            assert get_resp.status_code == 200
            data = get_resp.json()
            assert "defaults" in data
            assert any(m["method"] == "send_message" for m in data["methods"])

            # Operator and viewer cannot change policy
            op_resp = await client.post(
                "/api/v1/policy",
                headers={"Authorization": "Bearer tok-operator"},
                json={"method": "send_message", "decision": "allow"},
            )
            assert op_resp.status_code == 403

            # Owner can set and reset a policy override
            owner_set = await client.post(
                "/api/v1/policy",
                headers={"Authorization": "Bearer tok-owner"},
                json={"method": "send_message", "decision": "deny"},
            )
            assert owner_set.status_code == 200
            assert owner_set.json()["ok"] is True

            # Owner cannot lift account security tier via chat override
            owner_forbidden = await client.post(
                "/api/v1/policy",
                headers={"Authorization": "Bearer tok-owner"},
                json={"method": "account.DeleteAccount", "decision": "allow"},
            )
            assert owner_forbidden.status_code == 400
            assert owner_forbidden.json()["error"]["code"] == "policy_denied"

            owner_reset = await client.post(
                "/api/v1/policy",
                headers={"Authorization": "Bearer tok-owner"},
                json={"method": "send_message", "decision": "reset"},
            )
            assert owner_reset.status_code == 200
    finally:
        await storage.close()


@pytest.mark.asyncio
async def test_plugins_and_secret_redaction(tmp_path: Path) -> None:
    app, storage = await _build_app(tmp_path)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            list_resp = await client.get(
                "/api/v1/plugins", headers={"Authorization": "Bearer tok-viewer"}
            )
            assert list_resp.status_code == 200
            plugins = list_resp.json()["items"]
            assert any(p["name"] == "web-search" for p in plugins)

            # Viewer cannot toggle plugins
            viewer_toggle = await client.post(
                "/api/v1/plugins/web-search/toggle",
                headers={"Authorization": "Bearer tok-viewer"},
                json={"enabled": False},
            )
            assert viewer_toggle.status_code == 403

            # Owner can toggle and configure a secret without leaking it
            owner_toggle = await client.post(
                "/api/v1/plugins/web-search/toggle",
                headers={"Authorization": "Bearer tok-owner"},
                json={"enabled": False},
            )
            assert owner_toggle.status_code == 200

            secret_val = "sk-super-secret-plugin-key-12345"  # pragma: allowlist secret
            owner_cfg = await client.post(
                "/api/v1/plugins/web-search/config",
                headers={"Authorization": "Bearer tok-owner"},
                json={"key": "api_key", "value": secret_val},
            )
            assert owner_cfg.status_code == 200
            assert secret_val not in owner_cfg.text

            after_list = await client.get(
                "/api/v1/plugins", headers={"Authorization": "Bearer tok-owner"}
            )
            assert after_list.status_code == 200
            assert secret_val not in after_list.text

            logs_resp = await client.get(
                "/api/v1/logs", headers={"Authorization": "Bearer tok-owner"}
            )
            assert logs_resp.status_code == 200
            assert secret_val not in logs_resp.text
    finally:
        await storage.close()


@pytest.mark.asyncio
async def test_logs_memory_and_personas_crud_with_csrf(tmp_path: Path) -> None:
    app, storage = await _build_app(tmp_path)
    try:
        scope = MemoryScope()
        await storage.memory.put(
            MemoryFact(
                key="user.city",
                value="Moscow",
                category="profile",
                scope_key=scope.scope_key,
            )
        )
        await storage.personas.save_profile(
            PersonaProfile(
                persona_id="default",
                version=1,
                name="Default",
                role_description="Helpful assistant",
                style_rules="Concise",
                tone="neutral",
                conversation_language="ru",
                status=PersonaStatus.ACTIVE,
                created_by="owner-1",
            )
        )
        await storage.audit.record(
            AuditEntry(
                run_id="r-1",
                method="test.op",
                argument_preview="{}",
                succeeded=False,
                origin="test",
            )
        )

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            # Cookie session + CSRF check
            sess = await client.post("/api/v1/auth/session", json={"token": "tok-owner"})
            assert sess.status_code == 200
            csrf = sess.json()["csrf_token"]

            # Mutation without CSRF fails
            no_csrf = await client.post(
                "/api/v1/personas/default/examples",
                json={"user_input": "Привет", "assistant_reply": "Здравствуйте!"},
            )
            assert no_csrf.status_code == 403
            assert no_csrf.json()["error"]["code"] == "csrf_failed"

            # Add & remove persona example with CSRF
            add_ex = await client.post(
                "/api/v1/personas/default/examples",
                headers={"X-CSRF-Token": csrf},
                json={"user_input": "Привет", "assistant_reply": "Здравствуйте!"},
            )
            assert add_ex.status_code == 201
            ex_id = add_ex.json()["example_id"]

            list_p = await client.get("/api/v1/personas?persona_id=default")
            assert list_p.status_code == 200
            assert len(list_p.json()["examples"]) == 1

            del_ex = await client.delete(
                f"/api/v1/personas/examples/{ex_id}",
                headers={"X-CSRF-Token": csrf},
            )
            assert del_ex.status_code == 200
            assert del_ex.json()["removed"] is True

            # Memory delete & summary reset
            del_mem = await client.delete(
                f"/api/v1/memory?key=user.city&scope={scope.scope_key}",
                headers={"X-CSRF-Token": csrf},
            )
            assert del_mem.status_code == 200
            assert del_mem.json()["deleted"] is True

            reset_sum = await client.post(
                "/api/v1/memory/summary/reset",
                headers={"X-CSRF-Token": csrf},
                json={"scope_key": scope.scope_key},
            )
            assert reset_sum.status_code == 200

            # Logs filter only_errors=true
            err_logs = await client.get("/api/v1/logs?only_errors=true")
            assert err_logs.status_code == 200
            assert any(item["method"] == "test.op" for item in err_logs.json()["items"])
    finally:
        await storage.close()
