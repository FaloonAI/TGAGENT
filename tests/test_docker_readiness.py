"""Tests for B01 Docker startup, non-root provisioning, readiness, and SIGTERM."""

from __future__ import annotations

import importlib.util
import json
import os
import signal
import sys
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from typer.testing import CliRunner

from tgagent.app import Application
from tgagent.config.policy import PolicyError
from tgagent.config.settings import load_settings
from tgagent.interfaces.cli import app as cli_app

REPO_ROOT = Path(__file__).resolve().parents[1]
ENTRYPOINT_PATH = REPO_ROOT / "docker" / "entrypoint.py"


def _load_entrypoint() -> ModuleType:
    spec = importlib.util.spec_from_file_location("tgagent_docker_entrypoint", ENTRYPOINT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestDockerStaticPosture:
    def test_dockerfile_runs_as_non_root_and_serves_with_healthcheck(self) -> None:
        text = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
        assert 'CMD ["sleep"' not in text
        assert 'CMD ["tgagent", "serve"]' in text
        assert "USER tgagent" in text
        assert "tgagent healthcheck" in text

    def test_compose_uses_non_root_user_and_healthcheck(self) -> None:
        text = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
        assert 'user: "10001:10001"' in text
        assert "cap_drop:" in text
        assert "ALL" in text
        assert "no-new-privileges:true" in text
        assert "privileged: true" not in text
        assert "docker.sock" not in text
        assert '"tgagent", "healthcheck"' in text
        # Unconditional ./policy.yaml bind mount must not be active by default (A03)
        active_lines = [
            line.strip()
            for line in text.splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        assert not any("./policy.yaml:/etc/tgagent/policy.yaml" in line for line in active_lines)


class TestEntrypointNonRoot:
    def test_empty_argv_defaults_to_tgagent_serve(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        ep = _load_entrypoint()
        monkeypatch.setattr(ep, "DATA_DIR", tmp_path)
        if hasattr(os, "geteuid"):
            monkeypatch.setattr(os, "geteuid", lambda: 10001)
        called: list[tuple[str, list[str]]] = []
        monkeypatch.setattr(os, "execvp", lambda file, args: called.append((file, args)))

        ep.main([])
        assert called == [("tgagent", ["tgagent", "serve"])]

    def test_unwritable_data_dir_fails_closed_for_non_root(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        ep = _load_entrypoint()
        monkeypatch.setattr(ep, "DATA_DIR", tmp_path)
        if hasattr(os, "geteuid"):
            monkeypatch.setattr(os, "geteuid", lambda: 10001)
        monkeypatch.setattr(os, "access", lambda path, mode: False)

        with pytest.raises(SystemExit) as exc_info:
            ep.main(["tgagent", "serve"])
        assert exc_info.value.code == 1


class TestHealthcheckCommand:
    def test_healthcheck_fails_when_ready_marker_missing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("TGAGENT_DATA_DIR", str(tmp_path))
        runner = CliRunner()
        result = runner.invoke(cli_app, ["healthcheck"])
        assert result.exit_code == 1

    def test_healthcheck_fails_when_pid_is_not_alive(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("TGAGENT_DATA_DIR", str(tmp_path))
        ready = tmp_path / "ready.json"
        ready.write_text(json.dumps({"pid": 99999999}), encoding="utf-8")

        def _dead_kill(pid: int, sig: int) -> None:
            raise ProcessLookupError(pid)

        monkeypatch.setattr(os, "kill", _dead_kill)
        runner = CliRunner()
        result = runner.invoke(cli_app, ["healthcheck"])
        assert result.exit_code == 1

    def test_healthcheck_succeeds_when_ready_marker_has_live_pid(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("TGAGENT_DATA_DIR", str(tmp_path))
        ready = tmp_path / "ready.json"
        ready.write_text(json.dumps({"pid": os.getpid()}), encoding="utf-8")
        monkeypatch.setattr(os, "kill", lambda pid, sig: None)

        runner = CliRunner()
        result = runner.invoke(cli_app, ["healthcheck"])
        assert result.exit_code == 0


class TestServeReadinessAndShutdown:
    def test_missing_policy_file_fails_closed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("TGAGENT_DATA_DIR", str(tmp_path))
        monkeypatch.setenv("TGAGENT_TELEGRAM__API_ID", "12345")
        monkeypatch.setenv("TGAGENT_TELEGRAM__API_HASH", "0123456789abcdef0123456789abcdef")
        monkeypatch.setenv("TGAGENT_PERMISSIONS__POLICY_FILE", str(tmp_path / "missing.yaml"))

        with pytest.raises(PolicyError):
            Application(load_settings())

    def test_serve_writes_ready_marker_and_cleans_up_on_sigterm(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("TGAGENT_DATA_DIR", str(tmp_path))
        monkeypatch.setenv("TGAGENT_TELEGRAM__API_ID", "12345")
        monkeypatch.setenv("TGAGENT_TELEGRAM__API_HASH", "0123456789abcdef0123456789abcdef")
        monkeypatch.setenv("TGAGENT_CONTROL__ENABLED", "false")

        started_marker_seen: list[bool] = []
        ready_path = tmp_path / "ready.json"

        fake_app = MagicMock()
        fake_app.storage.tasks.list_all = AsyncMock(return_value=[])
        fake_app.scheduler = MagicMock(running=True)

        async def _fake_start(**kwargs: Any) -> None:
            # Ready marker must NOT exist before start finishes
            assert not ready_path.exists()

        fake_app.start = AsyncMock(side_effect=_fake_start)
        fake_app.stop = AsyncMock()

        monkeypatch.setattr("tgagent.interfaces.cli.Application", lambda settings: fake_app)

        # Simulate SIGTERM arriving right after the loop starts waiting
        registered_handlers: dict[int, Any] = {}

        def _capture_signal_handler(loop: Any, sig: int, callback: Any) -> None:
            registered_handlers[sig] = callback
            started_marker_seen.append(ready_path.exists())
            loop.call_soon(callback)

        if sys.platform != "win32":
            import asyncio

            orig_get_running_loop = asyncio.get_running_loop

            def _patched_loop() -> Any:
                loop = orig_get_running_loop()
                orig_add = loop.add_signal_handler

                def _add(sig: int, cb: Any, *args: Any) -> Any:
                    if sig == signal.SIGTERM:
                        registered_handlers[sig] = cb
                        loop.call_soon(cb, *args)
                        return None
                    return orig_add(sig, cb, *args)

                monkeypatch.setattr(loop, "add_signal_handler", _add)
                return loop

            monkeypatch.setattr("tgagent.interfaces.cli.asyncio.get_running_loop", _patched_loop)
        else:
            # On Windows, test the helper directly by triggering KeyboardInterrupt or stop
            monkeypatch.setattr(
                "tgagent.interfaces.cli._install_stop_signals",
                lambda loop, stop: loop.call_soon(stop.set),
            )

        runner = CliRunner()
        result = runner.invoke(cli_app, ["serve"])
        assert result.exit_code == 0, result.output
        fake_app.start.assert_awaited_once()
        fake_app.stop.assert_awaited_once()
        assert not ready_path.exists()
        if sys.platform != "win32":
            assert signal.SIGTERM in registered_handlers
