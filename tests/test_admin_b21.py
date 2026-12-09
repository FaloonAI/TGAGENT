"""Offline integration tests for B21 Admin API runs, static UI serving, TLS, and CLI wiring."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from tgagent.agent.events import AgentEvent, EventKind, RunResult
from tgagent.config.settings import AdminAPISettings, Settings
from tgagent.interfaces.admin import RuntimeAdmin
from tgagent.interfaces.admin_api import (
    AdminAPIConfig,
    AdminAPIContext,
    AdminAPIServer,
    AdminApprovalStore,
    AdminCredential,
    create_admin_asgi_app,
)
from tgagent.interfaces.admin_runs import AdminRunManager
from tgagent.interfaces.cli import _build_admin_api_server
from tgagent.risk import RiskTier
from tgagent.security.confirm import ConfirmationProvider, ConfirmationRequest
from tgagent.security.permissions import PermissionEngine
from tgagent.storage.models import Conversation, MessageRole, StoredMessage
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
            token="tok-viewer",  # pragma: allowlist secret
            actor_id="viewer-1",
            role="viewer",
            locale="ru",
        ),
    ]


@pytest.mark.asyncio
async def test_loopback_server_serves_static_dist_and_blocks_traversal(tmp_path: Path) -> None:
    dist_dir = tmp_path / "dist"
    assets_dir = dist_dir / "assets"
    assets_dir.mkdir(parents=True)
    (dist_dir / "index.html").write_text(
        "<!doctype html><html><body>TGAGENT UI</body></html>", encoding="utf-8"
    )
    (assets_dir / "app.js").write_text("console.log('ok');", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("do-not-leak", encoding="utf-8")

    storage = SQLiteStorage(tmp_path / "b21.db")
    await storage.connect()
    try:
        server = AdminAPIServer(
            AdminAPIConfig(host="127.0.0.1", port=0, web_dist_dir=dist_dir),
            AdminAPIContext(storage=storage, settings=Settings()),
            credentials=_creds(),
        )
        await server.start()
        try:
            base = f"http://127.0.0.1:{server.bound_port}"
            async with httpx.AsyncClient(base_url=base) as client:
                index_resp = await client.get("/")
                assert index_resp.status_code == 200
                assert "TGAGENT UI" in index_resp.text
                assert index_resp.headers["x-frame-options"] == "DENY"
                assert "content-security-policy" in index_resp.headers

                js_resp = await client.get("/assets/app.js")
                assert js_resp.status_code == 200
                assert "console.log('ok')" in js_resp.text

                traversal_resp = await client.get("/../secret.txt")
                assert traversal_resp.status_code in (403, 404)
                assert "do-not-leak" not in traversal_resp.text

                unauth_api = await client.get("/api/v1/health")
                assert unauth_api.status_code == 401

                auth_api = await client.get(
                    "/api/v1/health",
                    headers={"Authorization": "Bearer tok-owner"},
                )
                assert auth_api.status_code == 200
                assert auth_api.json()["ok"] is True
        finally:
            await server.stop()
    finally:
        await storage.close()


def test_admin_api_settings_fail_closed_on_remote_without_tls_and_wildcard_cors() -> None:
    with pytest.raises(ValidationError):
        AdminAPISettings(host="0.0.0.0", allow_remote=False, tls_enabled=False)

    with pytest.raises(ValidationError):
        AdminAPISettings(host="0.0.0.0", allow_remote=True, tls_enabled=False)

    with pytest.raises(ValidationError):
        AdminAPISettings(allowed_origins=["*"])

    cfg = AdminAPISettings(host="0.0.0.0", allow_remote=True, tls_enabled=True)
    assert cfg.host == "0.0.0.0"


@pytest.mark.asyncio
async def test_tls_server_requires_cert_and_key_files(tmp_path: Path) -> None:
    server = AdminAPIServer(
        AdminAPIConfig(host="0.0.0.0", port=0, allow_remote=True, tls_enabled=True),
        AdminAPIContext(),
        credentials=_creds(),
    )
    with pytest.raises(ValueError, match="tls_cert_file"):
        await server.start()


@pytest.mark.asyncio
async def test_cookie_session_csrf_and_rbac_for_runs(tmp_path: Path) -> None:
    storage = SQLiteStorage(tmp_path / "session.db")
    await storage.connect()
    try:
        approvals = AdminApprovalStore()

        class _QuickRuntime:
            async def run(self, prompt: str, **kwargs: Any) -> RunResult:
                return RunResult(run_id="r1", conversation_id="conv-1", answer=f"ok:{prompt}")

        run_manager = AdminRunManager(
            runtime_factory=lambda _p, _a: _QuickRuntime(),  # type: ignore[arg-type, return-value]
            approvals=approvals,
        )
        app = create_admin_asgi_app(
            AdminAPIConfig(),
            AdminAPIContext(
                storage=storage, settings=Settings(), approvals=approvals, run_manager=run_manager
            ),
            credentials=_creds(),
        )
        transport = httpx.ASGITransport(app=app)  # type: ignore[arg-type]
        async with httpx.AsyncClient(
            transport=transport, base_url="http://127.0.0.1:8420"
        ) as client:
            login_resp = await client.post("/api/v1/auth/session", json={"token": "tok-owner"})
            assert login_resp.status_code == 200
            csrf = login_resp.json()["csrf_token"]
            assert "tgagent_admin_session" in client.cookies

            no_csrf = await client.post("/api/v1/runs", json={"prompt": "ping"})
            assert no_csrf.status_code == 403
            assert no_csrf.json()["error"]["code"] == "csrf_failed"

            viewer_denied = await client.post(
                "/api/v1/runs",
                json={"prompt": "ping"},
                headers={"Authorization": "Bearer tok-viewer"},
            )
            assert viewer_denied.status_code == 403

            ok_run = await client.post(
                "/api/v1/runs",
                json={"prompt": "hello"},
                headers={"X-CSRF-Token": csrf},
            )
            assert ok_run.status_code == 202

            logout_resp = await client.delete(
                "/api/v1/auth/session",
                headers={"X-CSRF-Token": csrf},
            )
            assert logout_resp.status_code == 200
    finally:
        await run_manager.shutdown()
        await storage.close()


@pytest.mark.asyncio
async def test_interactive_run_confirm_approval_binding_and_history_persistence(
    tmp_path: Path,
) -> None:
    storage = SQLiteStorage(tmp_path / "runs.db")
    await storage.connect()
    try:
        settings = Settings()
        settings.llm.api_key = "sk-hidden-test-key"  # pragma: allowlist secret
        permissions = PermissionEngine(settings.permissions)
        approvals = AdminApprovalStore()

        class _ConfirmingRuntime:
            def __init__(self, provider: ConfirmationProvider | None) -> None:
                self._provider = provider

            async def run(
                self,
                prompt: str,
                *,
                conversation_id: str | None = None,
                on_event: Any = None,
                **kwargs: Any,
            ) -> RunResult:
                assert self._provider is not None
                conv_id = conversation_id or "conv-web-1"
                if await storage.conversations.get_conversation(conv_id) is None:
                    await storage.conversations.create_conversation(
                        Conversation(id=conv_id, title="Web chat", account_id="default")
                    )
                await storage.conversations.add_message(
                    StoredMessage(
                        id="m-user",
                        conversation_id=conv_id,
                        role=MessageRole.USER,
                        content={"text": prompt},
                    )
                )
                if on_event is not None:
                    await on_event(AgentEvent.make(EventKind.STEP_STARTED, "step 1"))

                outcome = await self._provider.confirm(
                    ConfirmationRequest(
                        method="telegram.send_message",
                        risk=RiskTier.EXTERNALLY_VISIBLE,
                        summary="Отправить сообщение в chat-1",
                        target="chat-1",
                        argument_digest="sha256:abc",
                    )
                )
                if outcome.approved:
                    assert outcome.binding is not None
                    matched, _ = outcome.binding.matches(
                        method_key="telegram.send_message",
                        argument_digest="sha256:abc",
                        actor_id=None,
                        target="chat-1",
                    )
                    assert matched is True
                    answer = "Сообщение отправлено"
                else:
                    answer = "Отменено администратором"

                await storage.conversations.add_message(
                    StoredMessage(
                        id="m-asst",
                        conversation_id=conv_id,
                        role=MessageRole.ASSISTANT,
                        content={"text": answer},
                    )
                )
                return RunResult(run_id="inner", conversation_id=conv_id, answer=answer)

        run_manager = AdminRunManager(
            runtime_factory=lambda provider, _acct: _ConfirmingRuntime(provider),  # type: ignore[return-value]
            approvals=approvals,
            secret_values={"sk-hidden-test-key"},
        )
        app = create_admin_asgi_app(
            AdminAPIConfig(),
            AdminAPIContext(
                storage=storage,
                settings=settings,
                admin=RuntimeAdmin(permissions=permissions, settings=settings),
                permissions=permissions,
                approvals=approvals,
                run_manager=run_manager,
            ),
            credentials=_creds(),
        )
        transport = httpx.ASGITransport(app=app)  # type: ignore[arg-type]
        headers = {"Authorization": "Bearer tok-owner"}
        async with httpx.AsyncClient(
            transport=transport, base_url="http://127.0.0.1:8420"
        ) as client:
            start_resp = await client.post(
                "/api/v1/runs",
                json={"prompt": "Отправь привет в chat-1"},
                headers=headers,
            )
            assert start_resp.status_code == 202
            run_id = start_resp.json()["run"]["run_id"]

            # Wait until confirmation request is registered.
            approval_id = None
            for _ in range(40):
                apr_resp = await client.get("/api/v1/approvals", headers=headers)
                pending = [a for a in apr_resp.json()["items"] if a["status"] == "pending"]
                if pending:
                    approval_id = pending[0]["approval_id"]
                    break
                await asyncio.sleep(0.02)
            run_data = (await client.get(f"/api/v1/runs/{run_id}", headers=headers)).json()["run"]
            assert approval_id is not None, (
                run_data["status"],
                run_data["error"],
                run_data["events"],
            )

            approve_resp = await client.post(
                f"/api/v1/approvals/{approval_id}/approve",
                json={"reason": "ok"},
                headers=headers,
            )
            assert approve_resp.status_code == 200

            final_run = None
            for _ in range(40):
                run_resp = await client.get(f"/api/v1/runs/{run_id}", headers=headers)
                data = run_resp.json()["run"]
                if data["status"] == "completed":
                    final_run = data
                    break
                await asyncio.sleep(0.02)
            assert final_run is not None
            assert final_run["answer"] == "Сообщение отправлено"
            assert final_run["conversation_id"] == "conv-web-1"

            conv_resp = await client.get("/api/v1/conversations", headers=headers)
            assert len(conv_resp.json()["items"]) == 1
            msgs_resp = await client.get(
                "/api/v1/conversations/conv-web-1/messages", headers=headers
            )
            contents = [m["content"]["text"] for m in msgs_resp.json()["items"]]
            assert contents == ["Отправь привет в chat-1", "Сообщение отправлено"]
    finally:
        await run_manager.shutdown()
        await storage.close()


@pytest.mark.asyncio
async def test_cli_build_admin_api_server_starts_on_loopback(tmp_path: Path) -> None:
    storage = SQLiteStorage(tmp_path / "cli_serve.db")
    await storage.connect()
    try:
        settings = Settings()
        settings.admin_api.enabled = True
        settings.admin_api.host = "127.0.0.1"
        settings.admin_api.port = 0

        class _FakeApp:
            def __init__(self) -> None:
                self.storage = storage
                self.permissions = PermissionEngine(settings.permissions)
                self.scheduler = None

            @property
            def telegram_connected(self) -> bool:
                return False

            def reload_llm(self) -> None:
                return None

            def reload_plugins(self) -> list[Any]:
                return []

            def build_runtime(self, *, confirmations: Any = None) -> Any:
                return None

        stop = asyncio.Event()
        server, run_manager = _build_admin_api_server(_FakeApp(), settings, stop_event=stop)  # type: ignore[arg-type]
        await server.start()
        try:
            assert server.bound_port > 0
            assert server.config.host == "127.0.0.1"
        finally:
            await run_manager.shutdown()
            await server.stop()
    finally:
        await storage.close()
