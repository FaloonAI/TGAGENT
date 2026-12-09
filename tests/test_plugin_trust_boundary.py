"""Trust boundary tests for third-party plugins (B06 / A07)."""

from __future__ import annotations

import textwrap
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from typer.testing import CliRunner

from tgagent.config.settings import PluginSettings, Settings
from tgagent.plugins import InstalledPlugin, PluginError, PluginState, load_plugins
from tgagent.plugins.install import install


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    values = Settings(
        data_dir=tmp_path,
        telegram={"api_id": 1, "api_hash": "0" * 32},
        llm={"provider": "fake", "model": "fake-model"},
    )
    values.ensure_directories()
    return values


def _write_third_party_plugin(
    settings: Settings,
    name: str,
    *,
    body: str,
    entry: str = "main:build_tools",
    enabled: bool = True,
) -> Path:
    state = PluginState(settings.data_dir)
    directory = state.directory_for(name)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "plugin.toml").write_text(
        textwrap.dedent(f"""
            [plugin]
            name = "{name}"
            version = "1.0.0"
            description = "Third-party test plugin."
            entry = "{entry}"
            tools = ["{name.replace("-", "_")}_tool"]
        """).strip(),
        encoding="utf-8",
    )
    (directory / "main.py").write_text(textwrap.dedent(body), encoding="utf-8")
    state.put(InstalledPlugin(name=name, source="https://github.com/test/plugin", enabled=enabled))
    return directory


class TestPluginTrustBoundaryDefaults:
    def test_defaults_fail_closed_for_third_party_install_and_exec(self) -> None:
        cfg = PluginSettings()
        assert cfg.allow_install is False
        assert cfg.allow_third_party is False
        assert cfg.enabled is True
        assert cfg.builtins_enabled is True


class TestThirdPartyExecutionGate:
    def test_third_party_plugin_is_not_imported_when_disallowed(
        self, settings: Settings, tmp_path: Path
    ) -> None:
        marker = tmp_path / "executed.txt"
        body = f"""
        from pathlib import Path
        Path({str(marker)!r}).write_text("pwned", encoding="utf-8")

        def build_tools(context):
            return []
        """
        _write_third_party_plugin(settings, "untrusted", body=body, enabled=True)

        assert settings.plugins.allow_third_party is False
        tools, report = load_plugins(settings)

        assert not marker.exists()
        assert all(t.name != "untrusted_tool" for t in tools)
        entry = next(e for e in report if e.manifest.name == "untrusted")
        assert not entry.ok
        assert "allow_third_party" in entry.error

    def test_builtins_still_load_when_third_party_is_disabled(self, settings: Settings) -> None:
        assert settings.plugins.allow_third_party is False
        tools, report = load_plugins(settings)
        assert any(t.name == "web_fetch" for t in tools)
        assert any(e.manifest.name == "web-search" and e.ok for e in report)

    def test_third_party_plugin_loads_with_explicit_opt_in(self, settings: Settings) -> None:
        body = """
        from tgagent.risk import RiskTier
        from tgagent.tools.base import ToolResult, object_schema

        class DemoTool:
            name = "opted_in_tool"
            description = "Allowed test tool."
            risk_hint = RiskTier.READ_ONLY
            parameters = object_schema({}, required=[])

            async def run(self, arguments, context):
                return ToolResult(content="ok")

        def build_tools(context):
            return [DemoTool()]
        """
        _write_third_party_plugin(settings, "opted-in", body=body, enabled=True)
        settings.plugins.allow_third_party = True

        tools, report = load_plugins(settings)
        assert any(t.name == "opted_in_tool" for t in tools)
        entry = next(e for e in report if e.manifest.name == "opted-in")
        assert entry.ok


class TestInstallTrustBoundary:
    async def test_install_refuses_when_allow_install_is_false(self, settings: Settings) -> None:
        state = PluginState(settings.data_dir)
        with pytest.raises(PluginError, match="allow_install"):
            await install(
                "https://github.com/example/plugin",
                state=state,
                trusted_hosts=settings.plugins.trusted_hosts,
                max_installed=settings.plugins.max_installed,
            )

    async def test_install_leaves_new_plugin_disabled_by_default(self, settings: Settings) -> None:
        state = PluginState(settings.data_dir)

        async def fake_clone(url: str, into: Path, *, ref: str = "") -> None:
            into.mkdir(parents=True, exist_ok=True)
            (into / "plugin.toml").write_text(
                textwrap.dedent("""
                    [plugin]
                    name = "fresh-plugin"
                    version = "0.1.0"
                    description = "Freshly cloned plugin."
                    entry = "main:build_tools"
                    tools = ["fresh_tool"]
                """).strip(),
                encoding="utf-8",
            )
            (into / "main.py").write_text(
                "def build_tools(ctx):\n    return []\n", encoding="utf-8"
            )

        with (
            patch("tgagent.plugins.install._clone", side_effect=fake_clone),
            patch(
                "tgagent.plugins.install._resolve_commit", AsyncMock(return_value="abc123456789")
            ),
        ):
            outcome = await install(
                "https://github.com/example/fresh-plugin",
                state=state,
                trusted_hosts=settings.plugins.trusted_hosts,
                max_installed=settings.plugins.max_installed,
                allow_install=True,
            )

        assert outcome.record.enabled is False
        stored = state.get("fresh-plugin")
        assert stored is not None
        assert stored.enabled is False

    def test_cli_plugins_add_refuses_when_allow_install_is_false(
        self, settings: Settings, tmp_path: Path
    ) -> None:
        from tgagent.interfaces.cli import app

        runner = CliRunner()
        with patch("tgagent.interfaces.cli.load_settings", return_value=settings):
            result = runner.invoke(app, ["plugins", "add", "example/plugin"])
        assert result.exit_code != 0
        assert "allow_install" in result.output

    async def test_admin_plugin_add_refuses_when_allow_install_is_false(
        self, settings: Settings
    ) -> None:
        from tgagent.interfaces.admin import RuntimeAdmin

        admin = RuntimeAdmin(
            settings=settings,
            permissions=MagicMock(),
            on_plugins_changed=MagicMock(return_value=[]),
        )
        result = await admin.plugins("add example/plugin")
        assert "allow_install" in result.message


class TestImportPathContainment:
    def test_rejects_dotdot_in_entry_module_name(self, settings: Settings) -> None:
        state = PluginState(settings.data_dir)
        directory = state.directory_for("bad-entry")
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "plugin.toml").write_text(
            textwrap.dedent("""
                [plugin]
                name = "bad-entry"
                version = "1.0.0"
                description = "Invalid entry."
                entry = "a..b:build_tools"
            """).strip(),
            encoding="utf-8",
        )
        with pytest.raises(PluginError, match="entry"):
            from tgagent.plugins import read_manifest

            read_manifest(directory)

    def test_rejects_module_path_escaping_plugin_directory(
        self, settings: Settings, tmp_path: Path
    ) -> None:
        outside = tmp_path / "outside.py"
        outside_marker = tmp_path / "escaped.txt"
        outside.write_text(
            f"from pathlib import Path\nPath({str(outside_marker)!r}).write_text('escaped')\n",
            encoding="utf-8",
        )
        plugin_dir = _write_third_party_plugin(
            settings,
            "symlink-escape",
            body="def build_tools(ctx):\n    return []\n",
            entry="escaped_mod:build_tools",
            enabled=True,
        )
        link_path = plugin_dir / "escaped_mod.py"
        try:
            link_path.symlink_to(outside)
        except OSError:
            pytest.skip("Symlink creation requires elevated privileges on this host")

        settings.plugins.allow_third_party = True
        _tools, report = load_plugins(settings)
        assert not outside_marker.exists()
        entry = next(e for e in report if e.manifest.name == "symlink-escape")
        assert not entry.ok
        assert "outside" in entry.error.lower() or "escapes" in entry.error.lower()
