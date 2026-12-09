# ADR-0007 (ADR-N11): Administrator localization and language isolation

- Status: Accepted (B20)
- Date: 2026-12-09
- References: `docs/next/LANGUAGE.md`, `docs/next/BACKLOG.md` (B20), `docs/next/ARCHITECTURE.md` (ADR-N08, ADR-N11)

## Context

`TGAGENT Next` requires a strict separation between engineering/machine artifacts and administrator-facing human communication:

1. Repository documentation, ADRs, prompt templates, code comments, identifiers, commands, paths, and machine-readable error codes must stay in English.
2. Authenticated administrator surfaces (interactive CLI, Telegram control bridge, `RuntimeAdmin`, Admin API human messages, Web UI, and owner notifications) must default to Russian (`ru`), with explicit opt-in English (`en`).
3. Non-admin chats (e.g., `autoreply` watches or participant chats with an assigned persona) have an independent conversation language and must never inherit administrator locale or privileges.
4. Untrusted incoming chat messages must never alter administrator role, policy, or locale.

Prior tasks introduced `tgagent.interfaces.admin_i18n` (B15), the Web UI catalog `web/src/i18n/messages.ts` (B16), Russian owner notifications (B19), Russian budget summaries (B14), and Russian `backup`/`restore`/`session-encrypt`/`rotate-key` CLI commands (B04). However, `Settings`, `agent/prompts.py`, `agent/runtime.py`, `interfaces/admin.py` (`policy`, `llm`, `plugins`), `interfaces/telegram_control.py`, `interfaces/help_text.py`, and the remaining `interfaces/cli.py` admin commands lacked unified `ru`/`en` localization and admin-vs-non-admin prompt isolation.

## Decision

1. **Typed administrator locale preference (`ru` default, `en` opt-in)**:
   - `AdminSettings(locale="ru")` on `Settings.admin` (`TGAGENT_ADMIN__LOCALE`) and `TelegramControlSettings.admin_locale` (`TGAGENT_CONTROL__ADMIN_LOCALE`) validate via `normalize_admin_locale`, accepting only `"ru"` or `"en"` and failing closed on unknown values.
   - `RuntimeAdmin`, `TelegramControlBridge`, `help_text.build_help`, `cli.py`, and `AdminAPIContext` resolve their default locale from this typed configuration (`"ru"` by default).

2. **Centralized catalog with no English fallback for Russian**:
   - `tgagent.interfaces.admin_i18n` holds the single backend catalog for error codes, confirmations, status/liveness output, `RuntimeAdmin` responses, `TelegramControlBridge` messages, `help_text` templates, and CLI administrative messages.
   - `localize(code, locale, **kwargs)` resolves `entry[locale]` directly without falling back to `"en"` when `locale == "ru"`. `catalog_keys()` and `missing_translations()` enable automated parity tests across backend and frontend (`web/src/i18n/messages.ts`) catalogs.

3. **English prompt templates with isolated administrator locale instruction**:
   - System prompt templates (`_ROLE`, `_CAPABILITIES`, `_STANDING_WORK`, `_LARGE_HISTORY`, `_TRUST`, `_PERMISSIONS`, `_STYLE`, `COMPACTION_PROMPT`) remain in English.
   - `build_system_blocks(..., admin_session=True, admin_locale=...)` appends a concise administrator-locale instruction in the uncached `# Context` block only when `admin_session=True`, preserving the stable cacheable prefix.
   - When `admin_session=False` (such as `AutoReplyWatcher` runs or non-owner callers), administrator locale is omitted and `Non-admin context` is marked isolated so `persona.effective_language` remains independent and admin privileges never leak.

4. **Stable machine identifiers and role/locale integrity**:
   - CLI command names/flags (`tgagent config check`, `plugins add`, etc.), Telegram control verbs (`policy`, `llm`, `plugin`, `ping`, `stop`, `help`, `flight`), API JSON keys, and `error.code` values remain English.
   - `tgagent config check` keeps `(missing)` alongside Russian status text so CI and automated checks remain deterministic.
   - Untrusted text in chats cannot mutate `Settings.admin.locale`, `RuntimeAdmin._locale`, or `AdminAPIContext.runtime_locale`; only authenticated owner settings actions (`PATCH /api/v1/settings`, config env/settings) may change it.

## Unsupported or Excluded Surfaces

The following surfaces are explicitly documented as outside administrator UI localization in B20:

- **Low-level exception defaults (`tgagent.errors.TgAgentError` subclasses) and `Settings.require_telegram()`**: kept as stable English fallback diagnostics when raised outside localized admin handlers (and asserted by offline CLI smoke checks).
- **`ConfirmationRequest.render()` structured field block (`Operation`, `Risk`, `Target`, `Policy`, `Details`)**: treated as machine-structured detail inside localized confirmation prompts.
- **External third-party plugin metadata (`manifest.description`, loader error strings)** and **telethon/provider raw error strings**: displayed verbatim from upstream/plugin sources.
- **Live LLM Russian output quality**: verified via `FakeProvider` prompt-construction assertions only; real provider language quality requires separate owner-approved live evaluation.
