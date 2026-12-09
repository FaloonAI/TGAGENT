"""B05 sandbox hardening regression tests (fail-closed defaults, isolation, quotas, cleanup)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from tgagent.config.settings import FeatureFlags, SandboxSettings, Settings
from tgagent.errors import SandboxError, SandboxUnavailable
from tgagent.sandbox import create_sandbox
from tgagent.sandbox.base import ExecutionRequest
from tgagent.sandbox.docker_runner import DockerSandbox
from tgagent.sandbox.subprocess_runner import SubprocessSandbox
from tgagent.tools.base import ToolContext
from tgagent.tools.code_tool import PythonTool


async def _deny_rpc(method: str, _arguments: dict[str, Any]) -> Any:
    raise RuntimeError(f"Telegram not connected ({method})")


class TestFailClosedDefaults:
    def test_code_execution_disabled_by_default(self) -> None:
        assert FeatureFlags().code_execution is False
        settings = Settings()
        assert settings.features.code_execution is False

    def test_sandbox_backend_disabled_by_default(self) -> None:
        sbx = SandboxSettings()
        assert sbx.backend == "disabled"
        assert sbx.allow_subprocess is False
        runner = create_sandbox(sbx)
        assert runner.name == "disabled"

    async def test_python_tool_refuses_under_default_settings(self, tmp_path: Path) -> None:
        settings = Settings(data_dir=tmp_path)
        ctx = ToolContext(
            settings=settings,
            run_id="test-b05-default",
            sandbox=create_sandbox(settings.sandbox),
        )
        res = await PythonTool().run({"code": "result = 1 + 1"}, ctx)
        assert res.is_error
        assert "disabled" in res.content.lower()


class TestNoUnsafeFallbackAndDevOnlySubprocess:
    def test_subprocess_requires_explicit_opt_in(self) -> None:
        sbx = SandboxSettings(backend="subprocess")
        with pytest.raises(SandboxError):
            create_sandbox(sbx)

    def test_subprocess_allowed_with_explicit_flag_or_setting(self) -> None:
        r1 = create_sandbox(SandboxSettings(backend="subprocess"), allow_subprocess=True)
        assert isinstance(r1, SubprocessSandbox)

        r2 = create_sandbox(SandboxSettings(backend="subprocess", allow_subprocess=True))
        assert isinstance(r2, SubprocessSandbox)

    def test_docker_missing_fails_closed_without_fallback(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr("shutil.which", lambda _name: None)
        with pytest.raises(SandboxUnavailable):
            create_sandbox(SandboxSettings(backend="docker"))


class TestDockerIsolationFlags:
    async def test_docker_argv_enforces_nonprivileged_and_cpu_memory_limits(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setattr(
            "shutil.which", lambda name: "/usr/bin/docker" if name == "docker" else None
        )
        settings = SandboxSettings(
            backend="docker",
            max_memory_mb=256,
            max_cpu_seconds=15,
            docker_network="none",
        )
        runner = DockerSandbox(settings)
        captured: dict[str, Any] = {}

        async def fake_exec(*args: Any, **kwargs: Any) -> Any:
            captured["args"] = list(args)
            captured["kwargs"] = kwargs
            proc = AsyncMock()
            proc.returncode = 0
            return proc

        with patch("asyncio.create_subprocess_exec", side_effect=fake_exec):
            await runner._spawn(tmp_path)

        argv = captured["args"]
        joined = " ".join(str(a) for a in argv)
        assert "--network=none" in argv
        assert "--read-only" in argv
        assert "--cap-drop=ALL" in argv
        assert "no-new-privileges" in joined
        assert "65534:65534" in argv
        assert "--pids-limit=64" in argv
        assert "--memory=256m" in argv
        assert "--memory-swap=256m" in argv
        assert any(str(a).startswith("--cpus=") for a in argv)
        assert "cpu=15:15" in joined or "--ulimit" in argv
        assert "docker.sock" not in joined


class TestSentinelAndCancelCleanup:
    async def test_sentinel_file_env_and_network_blocked(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        sentinel = tmp_path / "protected_secret.txt"
        sentinel.write_text("TOP_SECRET_VALUE", encoding="utf-8")
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-sentinel-secret")
        monkeypatch.setenv("TGAGENT_SESSION_ENC", "enc-sentinel-secret")

        runner = create_sandbox(
            SandboxSettings(backend="subprocess", timeout=15.0), allow_subprocess=True
        )
        code = (
            f"path = {str(sentinel)!r}\n"
            "try:\n"
            "    open(path).read()\n"
            "    result = 'FAIL_OPEN'\n"
            "except Exception:\n"
            "    try:\n"
            "        import os\n"
            "        result = 'FAIL_OS'\n"
            "    except Exception:\n"
            "        try:\n"
            "            import socket\n"
            "            result = 'FAIL_SOCKET'\n"
            "        except Exception:\n"
            "            result = 'BLOCKED'\n"
        )
        res = await runner.execute(ExecutionRequest(code=code, timeout=15.0), _deny_rpc)
        assert res.ok
        assert res.result == "BLOCKED"

    async def test_cancel_terminates_process_and_cleans_workdir(self, tmp_path: Path) -> None:
        runner = create_sandbox(
            SandboxSettings(backend="subprocess", timeout=30.0), allow_subprocess=True
        )
        created_dirs: list[Path] = []
        orig_spawn = runner._spawn

        async def tracking_spawn(workdir: Path) -> Any:
            created_dirs.append(workdir)
            return await orig_spawn(workdir)

        runner._spawn = tracking_spawn  # type: ignore[method-assign]

        task = asyncio.create_task(
            runner.execute(
                ExecutionRequest(
                    code="import time\nfor _ in range(100):\n    time.sleep(0.1)\n",
                    timeout=30.0,
                ),
                _deny_rpc,
            )
        )
        await asyncio.sleep(0.35)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert len(created_dirs) == 1
        assert not created_dirs[0].exists()
