"""Tests for B02: reproducible offline runtime, fail-closed config, and network guard."""

from __future__ import annotations

import asyncio
import socket
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tgagent.interfaces.cli import app
from tgagent.storage.sqlite import SQLiteStorage


def test_external_network_guard_blocks_remote_and_allows_loopback() -> None:
    """Tests must fail fast if anything attempts an external socket or DNS lookup."""
    with pytest.raises(RuntimeError, match="External network access is forbidden"):
        socket.create_connection(("example.com", 80), timeout=0.5)

    with pytest.raises(RuntimeError, match="External network access is forbidden"):
        socket.getaddrinfo("api.telegram.org", 443)

    # Loopback and socketpair (used by asyncio event loops) remain functional.
    addr_info = socket.getaddrinfo("127.0.0.1", 0, type=socket.SOCK_STREAM)
    assert addr_info

    sock_a, sock_b = socket.socketpair()
    try:
        sock_a.sendall(b"ping")
        assert sock_b.recv(4) == b"ping"
    finally:
        sock_a.close()
        sock_b.close()


def test_cli_demo_runs_offline_without_credentials(
    isolated_env: None,
    tmp_path: Path,
) -> None:
    """`tgagent demo` runs multi-step tools, SQLite roundtrip, and scheduler offline."""
    runner = CliRunner()
    result = runner.invoke(app, ["demo", "--data-dir", str(tmp_path)])

    assert result.exit_code == 0, result.output
    assert "Offline demo completed" in result.output
    assert "demo.status" in result.output
    assert "demo-heartbeat" in result.output

    db_path = tmp_path / "tgagent.db"
    assert db_path.exists()

    async def verify_db() -> None:
        store = SQLiteStorage(db_path)
        await store.connect()
        try:
            fact = await store.memory.get("demo.status")
            assert fact is not None
            assert fact.value == "offline-ready"

            task = await store.tasks.get_by_name("demo-heartbeat")
            assert task is not None
            assert task.run_count >= 1
        finally:
            await store.close()

    asyncio.run(verify_db())


def test_cli_fail_closed_without_telegram_credentials(isolated_env: None) -> None:
    """Normal runtime commands fail closed with exit code 1 when credentials are missing."""
    runner = CliRunner()

    check_res = runner.invoke(app, ["config", "check"])
    assert check_res.exit_code == 1
    assert "missing" in check_res.output.lower()

    serve_res = runner.invoke(app, ["serve"])
    assert serve_res.exit_code == 1
    assert "Telegram credentials are missing" in serve_res.output

    listen_res = runner.invoke(app, ["listen"])
    assert listen_res.exit_code == 1
    assert "Telegram credentials are missing" in listen_res.output
