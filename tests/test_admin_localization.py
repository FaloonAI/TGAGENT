"""TDD tests for B20: administrator localization verification and language isolation."""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from typer.testing import CliRunner

from tests.fakes import FakeClientManager, FakeControlEvent, FakeEntity
from tgagent.agent.prompts import build_system_blocks, build_system_prompt
from tgagent.agent.runtime import AgentRuntime, RuntimeDependencies
from tgagent.config.settings import (
    AutoReplySettings,
    Settings,
    TelegramControlSettings,
)
from tgagent.interfaces.admin import RuntimeAdmin
from tgagent.interfaces.admin_api import (
    AdminAPIConfig,
    AdminAPIContext,
    AdminCredential,
    create_admin_asgi_app,
)
from tgagent.interfaces.admin_i18n import (
    DEFAULT_ADMIN_LOCALE,
    catalog_keys,
    localize,
    missing_translations,
)
from tgagent.interfaces.autoreply import AutoReplyWatcher
from tgagent.interfaces.cli import app as cli_app
from tgagent.interfaces.help_text import build_help
from tgagent.interfaces.telegram_control import TelegramControlBridge
from tgagent.llm.providers.fake import FakeProvider, text_completion
from tgagent.persona.models import PersonaProfile, PersonaStatus, ResolvedPersona
from tgagent.security.consent import InMemoryConsentStore
from tgagent.security.permissions import PermissionEngine
from tgagent.storage.models import ChatWatch
from tgagent.storage.sqlite import SQLiteStorage
from tgagent.tools.base import ToolRegistry


def _has_cyrillic(text: str) -> bool:
    return any("\u0410" <= ch <= "\u044f" or ch in {"ё", "Ё"} for ch in text)


class TestLocaleConfigAndCatalog:
    def test_settings_and_control_default_to_ru_and_reject_invalid(self) -> None:
        settings = Settings(telegram={"api_id": 1, "api_hash": "x" * 32})
        assert settings.admin.locale == "ru"
        assert settings.control.admin_locale == "ru"

        en_settings = Settings(
            telegram={"api_id": 1, "api_hash": "x" * 32},
            admin={"locale": "EN"},
            control={"admin_locale": "en"},
        )
        assert en_settings.admin.locale == "en"
        assert en_settings.control.admin_locale == "en"

        with pytest.raises(ValueError, match="locale"):
            Settings(admin={"locale": "fr"})
        with pytest.raises(ValueError, match="locale"):
            TelegramControlSettings(admin_locale="de")

    def test_catalog_has_no_missing_keys_or_english_fallback_for_ru(self) -> None:
        assert DEFAULT_ADMIN_LOCALE == "ru"
        missing = missing_translations()
        assert missing == {"ru": [], "en": []}
        assert len(catalog_keys()) >= 20
        for key in catalog_keys():
            ru_text = localize(key, "ru")
            en_text = localize(key, "en")
            assert ru_text.strip()
            assert en_text.strip()

    def test_help_topics_fit_telegram_message_limit_in_both_locales(self) -> None:
        limit = TelegramControlSettings().max_reply_chars
        for loc in ("ru", "en"):
            for topic in ("", "policy", "llm", "flight", "tasks", "ping", "confirm", "unknown"):
                page = build_help("agent", autoreply=True, admin=True, topic=topic, locale=loc)  # type: ignore[arg-type]
                assert 0 < len(page) <= limit

    async def test_telegram_control_supports_explicit_english_opt_in(
        self, manager: FakeClientManager
    ) -> None:
        class _NoopRuntime:
            async def run(self, *_args: Any, **_kwargs: Any) -> Any:
                raise AssertionError("not used")

        bridge = TelegramControlBridge(
            manager,
            lambda: _NoopRuntime(),
            TelegramControlSettings(progress_updates=False, admin_locale="en"),
            me_id=1,
        )
        await bridge.handle_event(FakeControlEvent("agent stop", out=True))
        assert manager.client.sent[-1]["message"] == "Nothing is running in this chat."


class TestPromptTemplatesAndFakeProvider:
    async def test_fake_provider_receives_english_template_with_ru_admin_instruction(
        self, tmp_path: Path
    ) -> None:
        settings = Settings(
            data_dir=tmp_path,
            telegram={"api_id": 1, "api_hash": "x" * 32},
            llm={"provider": "fake", "model": "fake-b20", "stream": False},
        )
        storage = SQLiteStorage(tmp_path / "prompt_ru.db")
        await storage.connect()
        try:
            provider = FakeProvider(
                [text_completion("Готово: сводка подготовлена.")],
                model="fake-b20",
            )
            runtime = AgentRuntime(
                provider=provider,
                registry=ToolRegistry(),
                settings=settings,
                dependencies=RuntimeDependencies(conversations=storage.conversations),
            )
            result = await runtime.run("Что нового в чатах?")
            assert "Готово" in result.answer

            assert len(provider.requests) == 1
            system_text_sent = provider.requests[0].system
            # Template itself stays in English.
            assert "You are tgagent" in system_text_sent
            assert "Trust and safety" in system_text_sent
            # Admin locale instruction directs Russian reply by default.
            assert "Administrator locale: ru" in system_text_sent
            assert "Russian" in system_text_sent
        finally:
            await storage.close()

    async def test_fake_provider_supports_explicit_en_admin_locale(self, tmp_path: Path) -> None:
        settings = Settings(
            data_dir=tmp_path,
            telegram={"api_id": 1, "api_hash": "x" * 32},
            admin={"locale": "en"},
            llm={"provider": "fake", "model": "fake-b20", "stream": False},
        )
        storage = SQLiteStorage(tmp_path / "prompt_en.db")
        await storage.connect()
        try:
            provider = FakeProvider([text_completion("Done.")], model="fake-b20")
            runtime = AgentRuntime(
                provider=provider,
                registry=ToolRegistry(),
                settings=settings,
                dependencies=RuntimeDependencies(conversations=storage.conversations),
            )
            await runtime.run("Summarize today")
            system_text_sent = provider.requests[0].system
            assert "Administrator locale: en" in system_text_sent
            assert "English" in system_text_sent
        finally:
            await storage.close()

    async def test_non_admin_run_isolates_admin_locale_and_keeps_persona_language(
        self, tmp_path: Path
    ) -> None:
        settings = Settings(
            data_dir=tmp_path,
            telegram={"api_id": 1, "api_hash": "x" * 32},
            admin={"locale": "ru"},
            llm={"provider": "fake", "model": "fake-b20", "stream": False},
        )
        now = datetime.now(UTC)
        persona = ResolvedPersona(
            profile=PersonaProfile(
                persona_id="en-chat",
                version=1,
                name="Support",
                conversation_language="es",
                status=PersonaStatus.ACTIVE,
                created_at=now,
                updated_at=now,
            ),
            effective_language="es",
            effective_style="Concise.",
        )
        stable_admin, _ = build_system_blocks(settings, now=now, admin_session=True)
        stable_non_admin, per_run_non_admin = build_system_blocks(
            settings,
            now=now,
            admin_session=False,
            persona=persona,
        )
        assert stable_admin == stable_non_admin
        assert "Administrator locale:" not in per_run_non_admin
        assert "Conversation language: es" in per_run_non_admin
        assert "Non-admin context" in per_run_non_admin

        # Also verify via AgentRuntime + FakeProvider
        storage = SQLiteStorage(tmp_path / "prompt_nonadmin.db")
        await storage.connect()
        try:
            provider = FakeProvider([text_completion("Hola.")], model="fake-b20")
            runtime = AgentRuntime(
                provider=provider,
                registry=ToolRegistry(),
                settings=settings,
                dependencies=RuntimeDependencies(conversations=storage.conversations),
            )
            await runtime.run(
                "Hola",
                interactive=False,
                admin_session=False,
                persona=persona,
            )
            system_text_sent = provider.requests[0].system
            assert "Administrator locale:" not in system_text_sent
            assert "Conversation language: es" in system_text_sent
        finally:
            await storage.close()

    def test_build_system_prompt_exposes_admin_locale_only_for_admin(self) -> None:
        settings = Settings(telegram={"api_id": 1, "api_hash": "x" * 32})
        now = datetime.now(UTC)
        admin_prompt = build_system_prompt(settings, now=now, admin_session=True)
        user_prompt = build_system_prompt(settings, now=now, admin_session=False)
        assert "Administrator locale: ru" in admin_prompt
        assert "Administrator locale:" not in user_prompt


class TestRuntimeAdminAndControlLocalization:
    async def test_runtime_admin_defaults_to_russian_and_supports_english_opt_in(
        self, tmp_path: Path
    ) -> None:
        ru_settings = Settings(
            data_dir=tmp_path / "ru",
            telegram={"api_id": 1, "api_hash": "x" * 32},
            llm={"provider": "fake", "model": "fake-model"},
        )
        ru_settings.ensure_directories()
        ru_admin = RuntimeAdmin(ru_settings, PermissionEngine(ru_settings.permissions))

        policy_ru = ru_admin.policy("")
        assert _has_cyrillic(policy_ru.message)
        assert "externally_visible" in policy_ru.message

        allow_ru = ru_admin.policy("allow send_message")
        assert allow_ru.changed is True
        assert _has_cyrillic(allow_ru.message)
        assert "send_message" in allow_ru.message

        llm_ru = ru_admin.llm("")
        assert _has_cyrillic(llm_ru.message)
        assert "fake-model" in llm_ru.message

        plugins_ru = await ru_admin.plugins("add example/repo")
        assert _has_cyrillic(plugins_ru.message)
        assert "plugins.allow_install" in plugins_ru.message

        en_settings = Settings(
            data_dir=tmp_path / "en",
            telegram={"api_id": 1, "api_hash": "x" * 32},
            admin={"locale": "en"},
            llm={"provider": "fake", "model": "fake-model"},
        )
        en_settings.ensure_directories()
        en_admin = RuntimeAdmin(en_settings, PermissionEngine(en_settings.permissions))
        assert "Permission policy" in en_admin.policy("").message
        assert "Model" in en_admin.llm("").message

    async def test_telegram_control_russian_default_confirm_stop_and_help(
        self, manager: FakeClientManager, storage: SQLiteStorage
    ) -> None:
        class _DummyRuntime:
            def __init__(self) -> None:
                self.admin_sessions: list[bool] = []
                self.started = asyncio.Event()

            async def run(
                self,
                prompt: str,
                *,
                admin_session: bool = True,
                **_kwargs: Any,
            ) -> Any:
                from tgagent.agent.events import RunResult

                self.admin_sessions.append(admin_session)
                self.started.set()
                return RunResult(run_id="r", conversation_id="c", answer="Готово.")

        runtime = _DummyRuntime()
        settings = Settings(telegram={"api_id": 1, "api_hash": "x" * 32})
        admin = RuntimeAdmin(settings, PermissionEngine(settings.permissions))
        watcher = AutoReplyWatcher(
            storage.watches,
            AutoReplySettings(enabled=True, cooldown_seconds=0.0),
            me_id=1,
        )
        bridge = TelegramControlBridge(
            manager,
            lambda: runtime,
            TelegramControlSettings(progress_updates=False),
            me_id=1,
            watcher=watcher,
            admin=admin,
        )

        # Help is Russian by default with stable command examples
        await bridge.handle_event(FakeControlEvent("agent help", out=True))
        help_msg = manager.client.sent[-1]["message"]
        assert _has_cyrillic(help_msg)
        assert "agent ping" in help_msg

        # Ping is Russian by default while keeping stable metrics
        await bridge.handle_event(FakeControlEvent("agent ping", out=True))
        edits = [args["text"] for name, args in manager.client.calls if name == "edit_message"]
        ping_msg = edits[-1] if edits else manager.client.sent[-1]["message"]
        assert _has_cyrillic(ping_msg)
        assert "pong" in ping_msg

        # Stop when idle returns Russian
        await bridge.handle_event(FakeControlEvent("agent stop", out=True))
        assert _has_cyrillic(manager.client.sent[-1]["message"])

        # Confirmation prompt in Russian and accepts Russian "да" / "нет"
        from tgagent.interfaces.telegram_control import CommandSource
        from tgagent.risk import RiskTier
        from tgagent.security.confirm import ConfirmationRequest

        source = CommandSource(chat_id=-100123, message_id=10, instruction="send", from_self=True)
        asking = asyncio.create_task(
            bridge.ask_in_chat(
                source,
                ConfirmationRequest(
                    method="messages.SendMessage",
                    risk=RiskTier.EXTERNALLY_VISIBLE,
                    summary="Привет",
                    target="@alex",
                ),
            )
        )
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert _has_cyrillic(manager.client.sent[-1]["message"])
        assert await bridge.handle_event(FakeControlEvent("да", out=True))
        assert (await asking).approved is True

        # Untrusted chat text cannot switch admin locale or role
        stranger_event = FakeControlEvent(
            "agent locale en",
            sender_id=77,
            out=False,
            sender=FakeEntity(77, username="mallory"),
        )
        assert await bridge.handle_event(stranger_event) is False
        assert bridge._locale == "ru"
        assert admin.locale == "ru"

        # Autoreply non-admin run passes admin_session=False
        await storage.watches.create(
            ChatWatch(chat_id=555, instruction="Reply politely in English.")
        )
        await bridge.handle_event(
            FakeControlEvent(
                "Hello!",
                chat_id=555,
                sender_id=77,
                out=False,
                is_private=True,
                is_group=False,
            )
        )
        await runtime.started.wait()
        assert runtime.admin_sessions[-1] is False

    def test_help_text_supports_ru_default_and_en_opt_in(self) -> None:
        ru_help = build_help("agent", autoreply=True, admin=True)
        en_help = build_help("agent", autoreply=True, admin=True, locale="en")
        assert _has_cyrillic(ru_help)
        assert not _has_cyrillic(en_help)
        assert "agent policy" in ru_help
        assert "agent policy" in en_help


class TestCLILocalizationAndAdminAPI:
    def test_cli_config_check_and_plugins_add_are_russian_with_stable_tokens(
        self, isolated_env: None, tmp_path: Path
    ) -> None:
        runner = CliRunner()
        check_res = runner.invoke(cli_app, ["config", "check"])
        check_text = re.sub(r"\x1b\[[0-9;]*m", "", check_res.output)
        assert check_res.exit_code == 1
        assert _has_cyrillic(check_text)
        # CI and machine check token remains present
        assert "missing" in check_text.lower()

        settings = Settings(data_dir=tmp_path)
        with patch("tgagent.interfaces.cli.load_settings", return_value=settings):
            plug_res = runner.invoke(cli_app, ["plugins", "add", "example/plugin"])
        plug_text = re.sub(r"\x1b\[[0-9;]*m", "", plug_res.output)
        assert plug_res.exit_code != 0
        assert _has_cyrillic(plug_text)
        assert "plugins.allow_install" in plug_text

    def test_cli_supports_explicit_english_locale(self, isolated_env: None) -> None:
        runner = CliRunner()
        check_res = runner.invoke(
            cli_app,
            ["config", "check"],
            env={"TGAGENT_ADMIN__LOCALE": "en"},
        )
        check_text = re.sub(r"\x1b\[[0-9;]*m", "", check_res.output)
        assert check_res.exit_code == 1
        assert "Configuration check" in check_text
        assert not _has_cyrillic(check_text)

    async def test_admin_api_respects_settings_locale_and_blocks_non_owner_locale_change(
        self, tmp_path: Path
    ) -> None:
        storage = SQLiteStorage(tmp_path / "b20_api.db")
        await storage.connect()
        try:
            settings = Settings(data_dir=tmp_path)
            consent_store = InMemoryConsentStore()
            permissions = PermissionEngine(settings.permissions, consent_store=consent_store)
            admin = RuntimeAdmin(settings=settings, permissions=permissions)
            context = AdminAPIContext(
                storage=storage,
                settings=settings,
                admin=admin,
                permissions=permissions,
                consent_store=consent_store,
                runtime_locale=settings.admin.locale,
            )
            app = create_admin_asgi_app(
                AdminAPIConfig(),
                context,
                credentials=[
                    AdminCredential(token="tok-owner", actor_id="owner-1", role="owner"),
                    AdminCredential(token="tok-viewer", actor_id="view-1", role="viewer"),
                ],
            )
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://127.0.0.1:8420"
            ) as client:
                # Viewer cannot mutate locale
                viewer_res = await client.patch(
                    "/api/v1/settings",
                    headers={"Authorization": "Bearer tok-viewer"},
                    json={"locale": "en"},
                )
                assert viewer_res.status_code == 403
                assert viewer_res.json()["error"]["code"] == "forbidden"
                assert _has_cyrillic(viewer_res.json()["error"]["message"])
                assert context.runtime_locale == "ru"
                assert admin.locale == "ru"

                # Owner can explicitly opt in to English and it syncs RuntimeAdmin
                owner_res = await client.patch(
                    "/api/v1/settings",
                    headers={"Authorization": "Bearer tok-owner"},
                    json={"locale": "en"},
                )
                assert owner_res.status_code == 200
                assert context.runtime_locale == "en"
                assert admin.locale == "en"
        finally:
            await storage.close()
