"""Centralized localization catalog for administrative surfaces (LANGUAGE.md).

Russian (``ru``) is the default for all authenticated administrator surfaces.
English (``en``) is an explicit opt-in preference. Machine-readable error
codes, CLI command names, flags, and paths remain English regardless of the
selected locale.
"""

from __future__ import annotations

from typing import Any

from tgagent.config.settings import (
    DEFAULT_ADMIN_LOCALE,
    VALID_ADMIN_LOCALES,
    AdminLocale,
    normalize_admin_locale,
)

_CATALOG: dict[str, dict[AdminLocale, str]] = {
    # Error codes (stable English machine code -> localized human message)
    "auth_required": {
        "ru": "Требуется аутентификация администратора.",
        "en": "Administrator authentication is required.",
    },
    "invalid_credentials": {
        "ru": "Недействительные учётные данные администратора.",
        "en": "Invalid administrator credentials.",
    },
    "csrf_failed": {
        "ru": "Недействительный или отсутствующий CSRF-токен.",
        "en": "Invalid or missing CSRF token.",
    },
    "forbidden": {
        "ru": "Недостаточно прав для выполнения этого действия.",
        "en": "Insufficient permissions for this action.",
    },
    "invalid_role": {
        "ru": "Недопустимая роль администратора.",
        "en": "Invalid administrator role.",
    },
    "invalid_scope": {
        "ru": "Запрошенная область действия недоступна или недопустима.",
        "en": "The requested scope is invalid or not permitted.",
    },
    "invalid_locale": {
        "ru": "Поддерживаются только языки 'ru' и 'en'.",
        "en": "Only 'ru' and 'en' locales are supported.",
    },
    "not_found": {
        "ru": "Запрошенный ресурс не найден.",
        "en": "Requested resource was not found.",
    },
    "validation_error": {
        "ru": "Некорректные параметры запроса.",
        "en": "Invalid request parameters.",
    },
    "idempotency_conflict": {
        "ru": "Ключ идемпотентности уже использован с другим телом запроса.",
        "en": "Idempotency key was already used with a different request payload.",
    },
    "policy_denied": {
        "ru": "Операция запрещена политикой безопасности.",
        "en": "Operation denied by security policy.",
    },
    "unsupported_endpoint": {
        "ru": "Неизвестный или запрещённый эндпоинт.",
        "en": "Unknown or disallowed endpoint.",
    },
    "service_unavailable": {
        "ru": "Необходимая подсистема не настроена.",
        "en": "Required subsystem is not configured.",
    },
    "internal_error": {
        "ru": "Внутренняя ошибка сервера администрирования.",
        "en": "Internal admin server error.",
    },
    # Admin API confirmation / success messages
    "health_ok": {
        "ru": "Сервис администрирования работает.",
        "en": "Admin service is healthy.",
    },
    "status_ok": {
        "ru": "Состояние системы получено.",
        "en": "System status retrieved.",
    },
    "profile_saved": {
        "ru": "Профиль успешно сохранён.",
        "en": "Profile saved successfully.",
    },
    "profile_deleted": {
        "ru": "Назначение профиля удалено.",
        "en": "Profile assignment removed.",
    },
    "settings_updated": {
        "ru": "Настройки обновлены.",
        "en": "Settings updated.",
    },
    "job_created": {
        "ru": "Задача создана.",
        "en": "Job created.",
    },
    "job_cancelled": {
        "ru": "Задача отменена.",
        "en": "Job cancelled.",
    },
    "job_deleted": {
        "ru": "Задача удалена.",
        "en": "Job deleted.",
    },
    "subscription_created": {
        "ru": "Подписка создана.",
        "en": "Subscription created.",
    },
    "subscription_updated": {
        "ru": "Подписка обновлена.",
        "en": "Subscription updated.",
    },
    "subscription_deleted": {
        "ru": "Подписка отключена и уведомления отменены.",
        "en": "Subscription disabled and pending notifications cancelled.",
    },
    "notification_reconciled": {
        "ru": "Уведомление сверено администратором.",
        "en": "Notification reconciled by administrator.",
    },
    "approval_approved": {
        "ru": "Запрос подтверждён.",
        "en": "Approval request approved.",
    },
    "approval_denied": {
        "ru": "Запрос отклонён.",
        "en": "Approval request denied.",
    },
    "consent_revoked": {
        "ru": "Согласие отозвано.",
        "en": "Consent revoked.",
    },
    "emergency_stopped": {
        "ru": "Выполнена аварийная остановка активных процессов.",
        "en": "Emergency stop executed for active tasks and subscriptions.",
    },
    "policy_updated": {
        "ru": "Правило политики безопасности обновлено.",
        "en": "Security policy rule updated.",
    },
    "policy_reset": {
        "ru": "Переопределение политики сброшено.",
        "en": "Policy override reset.",
    },
    "plugin_updated": {
        "ru": "Состояние плагина обновлено.",
        "en": "Plugin state updated.",
    },
    "memory_deleted": {
        "ru": "Запись памяти удалена.",
        "en": "Memory entry deleted.",
    },
    "memory_summary_reset": {
        "ru": "Сводка памяти сброшена.",
        "en": "Memory summary reset.",
    },
    "persona_example_added": {
        "ru": "Пример персоны добавлен.",
        "en": "Persona example added.",
    },
    "persona_example_removed": {
        "ru": "Пример персоны удалён.",
        "en": "Persona example removed.",
    },
    # RuntimeAdmin: memory & persona
    "admin_memory_unavailable": {
        "ru": "Хранилище памяти не подключено.",
        "en": "Memory storage is not connected.",
    },
    "admin_summary_missing": {
        "ru": "Для области {scope_key} сводка отсутствует.",
        "en": "No summary exists for scope {scope_key}.",
    },
    "admin_summary_none": {
        "ru": "нет",
        "en": "none",
    },
    "admin_summary_empty": {
        "ru": "(пусто)",
        "en": "(empty)",
    },
    "admin_summary_reason": {
        "ru": " (причина: {reason})",
        "en": " (reason: {reason})",
    },
    "admin_summary_view": {
        "ru": (
            "Область: {scope_key}\n"
            "Статус: {status}{reason}\n"
            "Источники (fact_ids): {sources}\n"
            "Согласия (consent_refs): {consents}\n"
            "Сводка: {text}"
        ),
        "en": (
            "Scope: {scope_key}\n"
            "Status: {status}{reason}\n"
            "Sources (fact_ids): {sources}\n"
            "Consents (consent_refs): {consents}\n"
            "Summary: {text}"
        ),
    },
    "admin_summary_reset_missing": {
        "ru": "Для области {scope_key} сводка не найдена.",
        "en": "No summary was found for scope {scope_key}.",
    },
    "admin_summary_reset_done": {
        "ru": "Сводка памяти для области {scope_key} сброшена.",
        "en": "Memory summary reset for scope {scope_key}.",
    },
    "admin_persona_unconfigured": {
        "ru": "Хранилище персон не настроено.",
        "en": "Persona storage is not configured.",
    },
    "admin_persona_exists": {
        "ru": "Персона `{persona_id}` уже существует (версия v{version}).",
        "en": "Persona `{persona_id}` already exists (version v{version}).",
    },
    "admin_persona_state_active": {
        "ru": "активна",
        "en": "active",
    },
    "admin_persona_state_draft": {
        "ru": "черновик (preview)",
        "en": "draft (preview)",
    },
    "admin_persona_created": {
        "ru": "Персона `{persona_id}` v1 создана ({state_label}).",
        "en": "Persona `{persona_id}` v1 created ({state_label}).",
    },
    "admin_persona_not_found": {
        "ru": "Персона `{persona_id}` не найдена.",
        "en": "Persona `{persona_id}` was not found.",
    },
    "admin_persona_updated": {
        "ru": "Персона `{persona_id}` обновлена до v{version} ({state_label}).",
        "en": "Persona `{persona_id}` updated to v{version} ({state_label}).",
    },
    "admin_persona_assigned": {
        "ru": "Персона `{persona_id}` назначена для области `{scope_key}`.",
        "en": "Persona `{persona_id}` assigned to scope `{scope_key}`.",
    },
    "admin_persona_assignment_missing": {
        "ru": "Для области `{scope_key}` назначение персоны не найдено.",
        "en": "No persona assignment was found for scope `{scope_key}`.",
    },
    "admin_persona_assignment_reset": {
        "ru": "Назначение персоны для области `{scope_key}` сброшено.",
        "en": "Persona assignment reset for scope `{scope_key}`.",
    },
    "admin_persona_example_added": {
        "ru": "Пример `{example_id}` добавлен для `{persona_id}` ({scope_key}).",
        "en": "Example `{example_id}` added for `{persona_id}` ({scope_key}).",
    },
    "admin_persona_example_missing": {
        "ru": "Пример `{example_id}` не найден.",
        "en": "Example `{example_id}` was not found.",
    },
    "admin_persona_example_removed": {
        "ru": "Пример `{example_id}` удалён.",
        "en": "Example `{example_id}` removed.",
    },
    "admin_persona_inspect": {
        "ru": (
            "Персона `{persona_id}` v{version} ({status}): имя={name}, язык={language}, тон={tone}."
        ),
        "en": (
            "Persona `{persona_id}` v{version} ({status}): "
            "name={name}, language={language}, tone={tone}."
        ),
    },
    # RuntimeAdmin: policy
    "admin_policy_specify_reset": {
        "ru": "Укажите, какой метод сбросить.",
        "en": "Say which method to reset.",
    },
    "admin_policy_specify_decision": {
        "ru": "Укажите метод для `{head}`.",
        "en": "Say what to {head}.",
    },
    "admin_policy_unknown_verb": {
        "ru": "Неизвестная команда политики: {head!r}.",
        "en": "I do not know what {head!r} means here.",
    },
    "admin_policy_unknown_method": {
        "ru": (
            "❌ `{method}` не распознан как метод Telegram, поэтому разрешение "
            "ничего не откроет — проверьте написание через `tgagent config policy {method}` "
            "или поищите метод в API."
        ),
        "en": (
            "❌ `{method}` is not a Telegram method I recognise, so allowing it "
            "would be allowing nothing — check the spelling with "
            "`tgagent config policy {method}`, or ask me to search the API for it."
        ),
    },
    "admin_policy_changed": {
        "ru": (
            "✅ `{method}` → **{decision}** (риск: {risk})\n"
            "Действует сейчас и после перезапуска.\n"
            "{effect}\n"
            "_Записано в {filename}; отмена: `{trigger} policy remove {method}`._"
        ),
        "en": (
            "✅ `{method}` → **{decision}** (risk: {risk})\n"
            "In force now, and after a restart.\n"
            "{effect}\n"
            "_Written to {filename}; `{trigger} policy remove {method}` undoes it._"
        ),
    },
    "admin_policy_not_chat_set": {
        "ru": "Метод `{method}` не задавался из чата, сбрасывать нечего.\n{explanation}",
        "en": (
            "`{method}` was not set from a chat, so there is nothing to reset here. {explanation}"
        ),
    },
    "admin_policy_reset_done": {
        "ru": "✅ Для `{method}` восстановлено значение по умолчанию: **{decision}**.",
        "en": "✅ `{method}` is back to its default: **{decision}**.",
    },
    "admin_policy_explain_risk": {
        "ru": "· риск: **{risk}**",
        "en": "· risk: **{risk}**",
    },
    "admin_policy_explain_decision": {
        "ru": "· решение: **{decision}**",
        "en": "· decision: **{decision}**",
    },
    "admin_policy_explain_set_by": {
        "ru": "· задано правилом: {rules}",
        "en": "· set by: {rules}",
    },
    "admin_policy_overview_title": {
        "ru": "**Политика доступа**",
        "en": "**Permission policy**",
    },
    "admin_policy_overview_readonly": {
        "ru": "\n⚠️ **режим только чтения (`read-only`)** — все операции записи запрещены.",
        "en": "\n⚠️ **read-only mode** — every write is refused.",
    },
    "admin_policy_overview_unattended": {
        "ru": "\nФоновые запуски (unattended): **{decision}**",
        "en": "\nUnattended runs: **{decision}**",
    },
    "admin_policy_overview_per_method": {
        "ru": "\n**Переопределения по методам**",
        "en": "\n**Per-method**",
    },
    "admin_policy_overview_from_chat": {
        "ru": " _(из чата)_",
        "en": " _(from chat)_",
    },
    "admin_policy_overview_footer": {
        "ru": (
            "\n`{trigger} policy allow <method>` · `{trigger} policy deny <method>` · "
            "`{trigger} policy <method>` для проверки"
        ),
        "en": (
            "\n`{trigger} policy allow <method>` · `{trigger} policy deny <method>` · "
            "`{trigger} policy <method>` to check one"
        ),
    },
    "admin_policy_usage": {
        "ru": (
            "{problem}\n\n"
            "`{trigger} policy` — вся политика доступа\n"
            "`{trigger} policy <method>` — проверить решение для метода\n"
            "`{trigger} policy allow <method>` — разрешить (также `add`)\n"
            "`{trigger} policy confirm <method>` — запрашивать подтверждение\n"
            "`{trigger} policy deny <method>` — запретить\n"
            "`{trigger} policy remove <method>` — вернуть значение по умолчанию\n\n"
            "Принимаются оба формата имени: `send_message` или `messages.SendMessage`."
        ),
        "en": (
            "{problem}\n\n"
            "`{trigger} policy` — the whole policy\n"
            "`{trigger} policy <method>` — what would happen\n"
            "`{trigger} policy allow <method>` — permit it (also `add`)\n"
            "`{trigger} policy confirm <method>` — ask me each time\n"
            "`{trigger} policy deny <method>` — refuse it\n"
            "`{trigger} policy remove <method>` — back to the default\n\n"
            "Methods are named either way: `send_message` or `messages.SendMessage`."
        ),
    },
    "admin_policy_effect_allow": {
        "ru": "Теперь доступно и для автономных запусков без оператора.",
        "en": "Runs with nobody attached can do this now.",
    },
    "admin_policy_effect_confirm": {
        "ru": "Будет запрашиваться подтверждение; автономные запуски получают отказ.",
        "en": "I will ask you each time; unattended runs are refused.",
    },
    "admin_policy_effect_deny": {
        "ru": "Запрещено везде, включая интерактивный режим с оператором.",
        "en": "Refused everywhere, including when you are here.",
    },
    # RuntimeAdmin: llm
    "admin_llm_specify_reset": {
        "ru": "Укажите, какой параметр модели сбросить.",
        "en": "Say which setting to reset.",
    },
    "admin_llm_reset_done": {
        "ru": (
            "✅ Параметр `{field}` возвращён к значению из окружения. "
            "Перезапустите процесс для гарантированного применения настроек окружения."
        ),
        "en": (
            "✅ `{field}` is back to whatever the environment says. "
            "Restart to be certain it took, since the environment is only read at start-up."
        ),
    },
    "admin_llm_unknown_setting": {
        "ru": "Неизвестный параметр модели: {head!r}.",
        "en": "I do not know a model setting called {head!r}.",
    },
    "admin_llm_specify_value": {
        "ru": "Укажите значение для `{head}`.",
        "en": "Say what to set `{head}` to.",
    },
    "admin_llm_invalid_url": {
        "ru": "❌ Базовый URL должен начинаться с http:// или https:// — получено {value!r}.",
        "en": "❌ A base URL has to start with http:// or https:// — got {value!r}.",
    },
    "admin_llm_changed": {
        "ru": "✅ {field} → {shown}\nДействует со следующего запуска.",
        "en": "✅ {field} → {shown}\nIn force from the next run.",
    },
    "admin_llm_secret_deleted": {
        "ru": "_Сообщение с ключом удалено из чата для защиты секрета._",
        "en": "_I deleted your message so the key is not left in this chat._",
    },
    "admin_llm_baseurl_warning": {
        "ru": (
            "⚠️ Все обрабатываемые сообщения теперь направляются на этот endpoint. "
            "Используйте только доверенный адрес под вашим контролем."
        ),
        "en": (
            "⚠️ Every message I process now goes to that endpoint. Only point this "
            "at something you control."
        ),
    },
    "admin_llm_overview_title": {
        "ru": "**Модель LLM**",
        "en": "**Model**",
    },
    "admin_llm_overview_provider": {
        "ru": "· провайдер (provider): **{provider}**",
        "en": "· provider: **{provider}**",
    },
    "admin_llm_overview_model": {
        "ru": "· модель (model): **{model}**",
        "en": "· model: **{model}**",
    },
    "admin_llm_overview_api_key": {
        "ru": "· api key: {shown}",
        "en": "· api key: {shown}",
    },
    "admin_llm_overview_not_set": {
        "ru": "_не задан_",
        "en": "_not set_",
    },
    "admin_llm_overview_base_url": {
        "ru": "· base url: {shown}",
        "en": "· base url: {shown}",
    },
    "admin_llm_overview_provider_default": {
        "ru": "_по умолчанию для провайдера_",
        "en": "_provider default_",
    },
    "admin_llm_overview_chat_overrides": {
        "ru": "\n_Задано из чата: {keys}_",
        "en": "\n_Set from a chat: {keys}_",
    },
    "admin_llm_overview_footer": {
        "ru": "\n`{trigger} llm model <name>` · `{trigger} llm key <key>` · см. help",
        "en": "\n`{trigger} llm model <name>` · `{trigger} llm key <key>` · see help",
    },
    "admin_llm_usage": {
        "ru": (
            "{problem}\n\n"
            "`{trigger} llm` — текущие настройки модели\n"
            "`{trigger} llm model claude-opus-5`\n"
            "`{trigger} llm provider anthropic`\n"
            "`{trigger} llm key sk-…` — сообщение с ключом будет удалено\n"
            "`{trigger} llm url https://…` — OpenAI-совместимый endpoint\n"
            "`{trigger} llm reset model` — сбросить к значению из окружения"
        ),
        "en": (
            "{problem}\n\n"
            "`{trigger} llm` — what is configured now\n"
            "`{trigger} llm model claude-opus-5`\n"
            "`{trigger} llm provider anthropic`\n"
            "`{trigger} llm key sk-…` — I delete the message afterwards\n"
            "`{trigger} llm url https://…` — an OpenAI-compatible endpoint\n"
            "`{trigger} llm reset model` — back to the environment's value"
        ),
    },
    # RuntimeAdmin: plugins
    "admin_plugins_unknown_verb": {
        "ru": "Неизвестная команда плагинов: {verb!r}.",
        "en": "I do not know what {verb!r} means here.",
    },
    "admin_plugins_none": {
        "ru": "В этом развёртывании нет доступных плагинов.",
        "en": "No plugins are available in this deployment.",
    },
    "admin_plugins_title": {
        "ru": "**Плагины**",
        "en": "**Plugins**",
    },
    "admin_plugins_builtin": {
        "ru": "встроенный",
        "en": "built in",
    },
    "admin_plugins_tools_prefix": {
        "ru": "   инструменты: {tools}",
        "en": "   tools: {tools}",
    },
    "admin_plugins_footer": {
        "ru": (
            "\n`{trigger} plugin add <url>` · `off <name>` · `on <name>` · "
            "`set <name> <key> <value>` · `info <name>`"
        ),
        "en": (
            "\n`{trigger} plugin add <url>` · `off <name>` · `on <name>` · "
            "`set <name> <key> <value>` · `info <name>`"
        ),
    },
    "admin_plugins_install_disabled": {
        "ru": (
            "❌ Установка плагинов отключена (`plugins.allow_install=false`), "
            "поэтому используются только уже установленные плагины."
        ),
        "en": (
            "❌ Installing plugins is switched off here (`plugins.allow_install`), "
            "so the set of plugins is whatever is already on disk."
        ),
    },
    "admin_plugins_need_url": {
        "ru": "Укажите git URL плагина.",
        "en": "Give me the plugin's git URL.",
    },
    "admin_plugins_replaced": {
        "ru": " (заменена предыдущая версия)",
        "en": " (replacing what was there)",
    },
    "admin_plugins_installed": {
        "ru": "✅ Установлен **{name}** `{version}`{replaced}",
        "en": "✅ Installed **{name}** `{version}`{replaced}",
    },
    "admin_plugins_commit": {
        "ru": "   коммит `{ref}`",
        "en": "   commit `{ref}`",
    },
    "admin_plugins_available_now": {
        "ru": "\nДоступен сразу — перезапуск не требуется.",
        "en": "\nAvailable now — no restart needed.",
    },
    "admin_plugins_not_loaded": {
        "ru": "   ⚠️ не загружен: {error}",
        "en": "   ⚠️ not loaded: {error}",
    },
    "admin_plugins_trust_warning": {
        "ru": (
            "\n⚠️ Этот код выполняется внутри процесса агента с тем же доступом к "
            "аккаунту и ключам. Команда `plugin off` отключает его."
        ),
        "en": (
            "\n⚠️ This code now runs inside the agent, with the same access to "
            "your account and keys as the agent itself. `plugin off` stops it."
        ),
    },
    "admin_plugins_which_plugin": {
        "ru": "Укажите имя плагина.",
        "en": "Which plugin?",
    },
    "admin_plugins_removed": {
        "ru": "✅ Плагин **{name}** удалён с диска.",
        "en": "✅ Removed **{name}** and deleted its files.",
    },
    "admin_plugins_builtin_off": {
        "ru": (
            "✅ **{name}** входит в состав tgagent, поэтому он отключён, а не удалён. "
            "Включить обратно: `{trigger} plugin on {name}`."
        ),
        "en": (
            "✅ **{name}** ships with tgagent, so it is switched off rather than "
            "deleted. `{trigger} plugin on {name}` brings it back."
        ),
    },
    "admin_plugins_disabled": {
        "ru": "✅ Плагин **{name}** выключен. Его инструменты удалены из списка.",
        "en": "✅ **{name}** is off. Its tools are gone from my list.",
    },
    "admin_plugins_enabled_ok": {
        "ru": "✅ Плагин **{name}** включён. Инструменты: {tools}",
        "en": "✅ **{name}** is on. Tools: {tools}",
    },
    "admin_plugins_enabled_fail": {
        "ru": "⚠️ Плагин **{name}** включён, но не загружен: {detail}",
        "en": "⚠️ **{name}** is on but not loading: {detail}",
    },
    "admin_plugins_not_installed": {
        "ru": "он не установлен",
        "en": "it is not installed",
    },
    "admin_plugins_set_usage": {
        "ru": "Укажите плагин, ключ и значение: `{trigger} plugin set web-search api_key sk-...`",
        "en": (
            "Say which plugin, which key, and the value: "
            "`{trigger} plugin set web-search api_key sk-...`"
        ),
    },
    "admin_plugins_set_done": {
        "ru": "✅ **{name}**: {key} → {shown}",
        "en": "✅ **{name}**: {key} → {shown}",
    },
    "admin_plugins_info_missing": {
        "ru": "Плагин {name!r} не найден. Список: `{trigger} plugin list`.",
        "en": "No plugin named {name!r}. `{trigger} plugin list` shows them.",
    },
    "admin_plugins_info_no_desc": {
        "ru": "_без описания_",
        "en": "_no description_",
    },
    "admin_plugins_info_source": {
        "ru": "· источник: {source}",
        "en": "· source: {source}",
    },
    "admin_plugins_info_enabled": {
        "ru": "· включён: {value}",
        "en": "· enabled: {value}",
    },
    "admin_plugins_info_yes": {
        "ru": "да",
        "en": "yes",
    },
    "admin_plugins_info_no": {
        "ru": "нет",
        "en": "no",
    },
    "admin_plugins_info_status": {
        "ru": "· статус: {status}",
        "en": "· status: {status}",
    },
    "admin_plugins_info_loaded": {
        "ru": "загружен",
        "en": "loaded",
    },
    "admin_plugins_info_requires": {
        "ru": "· зависимости: {reqs} — {state}",
        "en": "· requires: {reqs} — {state}",
    },
    "admin_plugins_info_all_present": {
        "ru": "все установлены",
        "en": "all present",
    },
    "admin_plugins_info_missing_reqs": {
        "ru": "отсутствуют {missing}",
        "en": "missing {missing}",
    },
    "admin_plugins_info_config": {
        "ru": "· конфигурация: {shown}",
        "en": "· config: {shown}",
    },
    "admin_plugins_usage": {
        "ru": (
            "{problem}\n\n"
            "`{trigger} plugin list` — установленные и загруженные плагины\n"
            "`{trigger} plugin add owner/repo` — установить с GitHub\n"
            "`{trigger} plugin off web-search` — отключить без удаления\n"
            "`{trigger} plugin on web-search` — включить снова\n"
            "`{trigger} plugin set web-search api_key sk-…` — настроить параметр\n"
            "`{trigger} plugin remove <name>` — удалить\n"
            "`{trigger} plugin info <name>` — подробная информация\n\n"
            "Плагин выполняется внутри процесса агента с правами вашего аккаунта. "
            "Устанавливайте только доверенный код."
        ),
        "en": (
            "{problem}\n\n"
            "`{trigger} plugin list` — what is installed, and what is loading\n"
            "`{trigger} plugin add owner/repo` — install from GitHub\n"
            "`{trigger} plugin off web-search` — stop it without deleting it\n"
            "`{trigger} plugin on web-search` — start it again\n"
            "`{trigger} plugin set web-search api_key sk-…` — configure it\n"
            "`{trigger} plugin remove <name>` — delete it\n"
            "`{trigger} plugin info <name>` — everything about one\n\n"
            "A plugin runs inside the agent with your account's access. Install only "
            "what you would trust with the account itself."
        ),
    },
    # TelegramControlBridge
    "control_stop_idle": {
        "ru": "В этом чате сейчас нет активной задачи.",
        "en": "Nothing is running in this chat.",
    },
    "control_stopping": {
        "ru": "Останавливаю.",
        "en": "Stopping.",
    },
    "control_halt_reason": {
        "ru": "Остановлено оператором (stop).",
        "en": "Halted by operator (stop).",
    },
    "control_reset_done": {
        "ru": "Для этого чата начат новый диалог.",
        "en": "Started a fresh conversation for this chat.",
    },
    "control_busy": {
        "ru": (
            "Предыдущий запрос ещё выполняется. Отправьте `{trigger} stop`, чтобы остановить его."
        ),
        "en": ("Still working on the previous request here. Send `{trigger} stop` to cancel it."),
    },
    "control_queued": {
        "ru": "В очереди",
        "en": "Queued",
    },
    "control_working": {
        "ru": "Выполняю",
        "en": "Working on it",
    },
    "control_thinking": {
        "ru": "Думаю",
        "en": "Thinking",
    },
    "control_writing": {
        "ru": "Формирую ответ",
        "en": "Writing the answer",
    },
    "control_compacting": {
        "ru": "Сжимаю контекст диалога",
        "en": "Compacting the conversation",
    },
    "control_cancelled": {
        "ru": "Отменено.",
        "en": "Cancelled.",
    },
    "control_run_failed": {
        "ru": "⚠️ Ошибка выполнения: {error}",
        "en": "⚠️ That failed: {error}",
    },
    "control_llm_transient_error": {
        "ru": "⚠️ Модель временно перегружена или недоступна после повторных попыток: {error}",
        "en": "⚠️ The language model is temporarily overloaded or unavailable after retries: {error}",
    },
    "control_step": {
        "ru": "шаг {step}",
        "en": "step {step}",
    },
    "control_tool_calls": {
        "ru": "вызовов инструментов: {count}",
        "en": "{count} tool call{plural}",
    },
    "control_confirm_prompt": {
        "ru": (
            "⚠️ **Требуется подтверждение** ({risk})\n"
            "```\n{rendered}\n```\n"
            "Ответьте `да` (`yes`) для разрешения или `нет` (`no`) для отказа."
        ),
        "en": (
            "⚠️ **Confirmation needed** ({risk})\n"
            "```\n{rendered}\n```\n"
            "Reply `yes` to allow or `no` to refuse."
        ),
    },
    "control_confirm_waiting": {
        "ru": "Ожидаю ответа `да` (`yes`) или `нет` (`no`)",
        "en": "Waiting for your `yes` or `no`",
    },
    "control_confirm_disabled": {
        "ru": "Подтверждение в чате отключено (`control.confirm_in_chat=false`).",
        "en": "control.confirm_in_chat is disabled.",
    },
    "control_confirm_already_open": {
        "ru": "В этом чате уже открыт другой запрос подтверждения.",
        "en": "Another confirmation is already open in this chat.",
    },
    "control_confirm_approved": {
        "ru": "Одобрено в чате.",
        "en": "Approved in the chat.",
    },
    "control_confirm_refused": {
        "ru": "Отклонено в чате.",
        "en": "Refused in the chat.",
    },
    "control_confirm_no_chat": {
        "ru": "К этому запуску не привязан чат, запросить подтверждение некому.",
        "en": "No chat is attached to this run, so nobody could be asked.",
    },
    "control_admin_unavailable": {
        "ru": "Слушатель запущен без панели администрирования, менять настройки из чата нельзя.",
        "en": (
            "This listener was started without an administration surface, so I "
            "cannot change settings from here."
        ),
    },
    "control_admin_owner_only": {
        "ru": "Только владелец аккаунта может менять политику доступа или настройки модели.",
        "en": (
            "Only the account owner can change the policy or the model, and this "
            "message is not from them."
        ),
    },
    "control_admin_busy": {
        "ru": (
            "Сейчас выполняется задача. Дождитесь завершения или отправьте "
            "`{trigger} stop`, затем повторите команду."
        ),
        "en": (
            "Something is still running. Wait for it, or send `{trigger} stop`, then try again."
        ),
    },
    "control_ping_roundtrip": {
        "ru": "задержка отправки (round-trip): `{ms:.0f} ms`",
        "en": "send round-trip: `{ms:.0f} ms`",
    },
    "control_ping_lag": {
        "ru": "команда дошла за: `{reached}`",
        "en": "command reached me in: `{reached}`",
    },
    "control_ping_listening": {
        "ru": "время работы: `{uptime}`",
        "en": "listening for: `{uptime}`",
    },
    "control_ping_activity": {
        "ru": "активных запусков: `{active}` · команд за минуту: `{used}/{limit}`",
        "en": "runs in flight: `{active}` · commands this minute: `{used}/{limit}`",
    },
    "control_conn_unreported": {
        "ru": "подключение: `нет данных`",
        "en": "connection: `not reporting`",
    },
    "control_conn_disconnected": {
        "ru": "⚠️ **клиент отключён** — переподключение",
        "en": "⚠️ **the client is disconnected** — reconnecting",
    },
    "control_conn_healthy": {
        "ru": "норма",
        "en": "healthy",
    },
    "control_conn_stale": {
        "ru": "**устарело, переподключение**",
        "en": "**stale, rebuilding**",
    },
    "control_conn_last_heard": {
        "ru": "последнее событие Telegram: `{idle} назад` · {state}",
        "en": "last heard from Telegram: `{idle} ago` · {state}",
    },
    "control_sched_unwired": {
        "ru": "планировщик задач: `не подключён`",
        "en": "scheduled tasks: `not wired up`",
    },
    "control_sched_unreadable": {
        "ru": "планировщик задач: `ошибка чтения ({error})`",
        "en": "scheduled tasks: `unreadable ({error})`",
    },
    "control_sched_none": {
        "ru": "{state} · активных задач нет",
        "en": "{state} · no enabled tasks",
    },
    "control_sched_off": {
        "ru": (
            "⚠️ **активных задач: {count}, но планировщик ВЫКЛЮЧЕН** — ни одна "
            "не выполнится. Перезапустите без `--no-scheduler`."
        ),
        "en": (
            "⚠️ **{count} enabled task(s), but the scheduler is OFF** — none of "
            "them will run. Restart the listener without `--no-scheduler`."
        ),
    },
    "control_sched_running": {
        "ru": "scheduler: `running` · задач: {count} · следующий запуск {when}",
        "en": "scheduler: `running` · {count} task(s) · next {when}",
    },
    "control_sched_next_unknown": {
        "ru": "неизвестно",
        "en": "unknown",
    },
    "control_sched_next_in": {
        "ru": "через {duration}",
        "en": "in {duration}",
    },
    "control_sched_next_overdue": {
        "ru": "сейчас (просрочено / overdue)",
        "en": "now (overdue)",
    },
    "control_flight_disabled": {
        "ru": (
            "Автоответы отключены, поэтому режим полёта не сработает. "
            "Задайте `TGAGENT_AUTOREPLY__ENABLED=true` и перезапустите слушатель."
        ),
        "en": (
            "Automatic replies are switched off, so flight mode would do nothing. "
            "Set `TGAGENT_AUTOREPLY__ENABLED=true` and restart the listener."
        ),
    },
    "control_flight_off_done": {
        "ru": "✈️ Режим полёта выключен. Я больше не отвечаю в личных чатах.",
        "en": "✈️ Flight mode off. I am not answering anyone for you.",
    },
    "control_flight_was_off": {
        "ru": "Режим полёта не был включён.",
        "en": "Flight mode was not on.",
    },
    "control_flight_status_off": {
        "ru": (
            "✈️ Режим полёта выключен.\n"
            "`{trigger} flight on` · `{trigger} flight on 3` на три часа\n"
            "`{trigger} flight on 3 передай, что отвечу после прилёта`"
        ),
        "en": (
            "✈️ Flight mode is off.\n"
            "`{trigger} flight on` · `{trigger} flight on 3` for three hours\n"
            "`{trigger} flight on 3 tell them I'll answer when I land`"
        ),
    },
    "control_flight_status_on": {
        "ru": (
            "✈️ **Режим полёта включён** — отвечаю на личные чаты от вашего имени.\n"
            "· ответов: {sent}/{max_replies}{left_part}\n"
            "· «{instruction}»\n\n"
            "`{trigger} flight off` чтобы остановить."
        ),
        "en": (
            "✈️ **Flight mode is on** — answering private chats as you.\n"
            "· {sent}/{max_replies} replies{left_part}\n"
            "· “{instruction}”\n\n"
            "`{trigger} flight off` to stop."
        ),
    },
    "control_flight_on": {
        "ru": (
            "✈️ **Режим полёта включён.** Отвечаю на личные чаты в течение "
            "{duration}, не более {max_replies} ответов.\n"
            "· «{instruction}»\n"
            "· группы и каналы не затрагиваются\n"
            "· автоматическая пометка зависит от настроек раскрытия ИИ"
            "{expires_part}\n\n"
            "`{trigger} flight off` по прилёте · `{trigger} watches` для проверки."
        ),
        "en": (
            "✈️ **Flight mode on.** I will answer private chats as you for "
            "{duration}, up to {max_replies} replies.\n"
            "· “{instruction}”\n"
            "· groups and channels are left alone\n"
            "· automatic disclosure follows configured settings"
            "{expires_part}\n\n"
            "`{trigger} flight off` when you land · `{trigger} watches` to check."
        ),
    },
    "control_flight_duration_default": {
        "ru": "заданного интервала",
        "en": "a while",
    },
    "control_flight_minutes_left": {
        "ru": ", осталось {minutes} мин",
        "en": ", {minutes} min left",
    },
    "control_flight_expires": {
        "ru": "\n· истекает {expires_at}",
        "en": "\n· expires {expires_at}",
    },
    "control_watches_disabled": {
        "ru": (
            "Автоответы отключены. Чтобы включить их, задайте "
            "`TGAGENT_AUTOREPLY__ENABLED=true` и перезапустите слушатель."
        ),
        "en": (
            "Automatic replies are switched off. To use them, set "
            "`TGAGENT_AUTOREPLY__ENABLED=true` and restart the listener — then ask "
            "me to reply to someone for you."
        ),
    },
    "control_watches_empty": {
        "ru": "Сейчас нет чатов с включённым автоответом.",
        "en": "I am not answering any chats for you.",
    },
    "control_watches_title": {
        "ru": "**Активные автоответы**",
        "en": "**Answering for you**",
    },
    "control_watches_no_expiry": {
        "ru": "без срока",
        "en": "no expiry",
    },
    "control_watches_minutes_left": {
        "ru": "осталось {minutes} мин",
        "en": "{minutes} min left",
    },
    "control_watches_item": {
        "ru": "· **{chat}** — ответов {sent}/{max_replies}, {left}",
        "en": "· **{chat}** — {sent}/{max_replies} replies, {left}",
    },
    "control_watches_footer": {
        "ru": "\nОтправьте `{trigger} unwatch`, чтобы остановить все автоответы.",
        "en": "\nSend `{trigger} unwatch` to stop all of them.",
    },
    "control_unwatch_disabled": {
        "ru": "Автоответы отключены, активных правил не было.",
        "en": "Automatic replies are switched off, so nothing was running.",
    },
    "control_unwatch_empty": {
        "ru": "Активных правил автоответа не было.",
        "en": "I was not answering any chats for you.",
    },
    "control_unwatch_done": {
        "ru": "Автоответы остановлены (отключено правил: {count}).",
        "en": "Stopped answering {count} chat{plural}.",
    },
    # CLI interactive & administrative messages
    "cli_error_prefix": {
        "ru": "[red]Ошибка:[/red] {message}",
        "en": "[red]Error:[/red] {message}",
    },
    "cli_confirm_title": {
        "ru": "Требуется подтверждение",
        "en": "Confirmation required",
    },
    "cli_confirm_allow": {
        "ru": "Разрешить эту операцию?",
        "en": "Allow this operation?",
    },
    "cli_confirm_remember": {
        "ru": "Разрешить дальнейшие вызовы {method} до конца текущего запуска?",
        "en": "Allow further {method} calls for the rest of this run?",
    },
    "cli_confirm_declined": {
        "ru": "Отклонено оператором в терминале.",
        "en": "Declined at the prompt.",
    },
    "cli_confirm_approved": {
        "ru": "Подтверждено оператором в терминале.",
        "en": "Approved at the prompt.",
    },
    "cli_login_phone": {
        "ru": "Номер телефона (например, +15551234567)",
        "en": "Phone number (e.g. +15551234567)",
    },
    "cli_login_code": {
        "ru": "Код подтверждения из Telegram",
        "en": "Login code from Telegram",
    },
    "cli_login_password": {
        "ru": "Пароль двухфакторной аутентификации",
        "en": "Two-factor password",
    },
    "cli_login_already": {
        "ru": "[green]Сессия уже авторизована.[/green]",
        "en": "[green]Already signed in.[/green]",
    },
    "cli_login_success": {
        "ru": "[green]Вход выполнен успешно.[/green]",
        "en": "[green]Signed in successfully.[/green]",
    },
    "cli_login_session_note": {
        "ru": "\n[dim]Файл сессии содержит учётные данные и исключён из Git.[/dim]",
        "en": (
            "\n[dim]The session file is an authenticated credential. It is "
            "git-ignored; keep it that way.[/dim]"
        ),
    },
    "cli_logout_revoked": {
        "ru": "[green]Выход выполнен; сессия отозвана в Telegram.[/green]",
        "en": "[green]Signed out; the session was revoked on Telegram.[/green]",
    },
    "cli_logout_local": {
        "ru": "[yellow]Активной сессии не было; локальные файлы удалены.[/yellow]",
        "en": "[yellow]No active session; local files removed.[/yellow]",
    },
    "cli_whoami_signed_in": {
        "ru": "[green]Выполнен вход как[/green] {name}",
        "en": "[green]Signed in as[/green] {name}",
    },
    "cli_yes_warning": {
        "ru": "[yellow]--yes: подтверждения для этого запуска одобряются автоматически.[/yellow]",
        "en": "[yellow]--yes: confirmations are auto-approved for this run.[/yellow]",
    },
    "cli_chat_title": {
        "ru": "Интерактивная сессия",
        "en": "Interactive session",
    },
    "cli_chat_banner": {
        "ru": (
            "tgagent {version} · аккаунт {account} · инструментов: {tools} · sandbox: {sandbox}\n"
            "Введите запрос. Ctrl-C отменяет запуск, Ctrl-D или /exit завершают сессию."
        ),
        "en": (
            "tgagent {version} · account {account} · {tools} tools · sandbox: {sandbox}\n"
            "Type your request. Ctrl-C cancels a run, Ctrl-D exits."
        ),
    },
    "cli_chat_goodbye": {
        "ru": "\n[dim]До свидания.[/dim]",
        "en": "\n[dim]Goodbye.[/dim]",
    },
    "cli_cancelled": {
        "ru": "[yellow]Отменено.[/yellow]",
        "en": "[yellow]Cancelled.[/yellow]",
    },
    "cli_autoreply_disabled": {
        "ru": (
            "[yellow]Автоответы отключены[/yellow] "
            "(`TGAGENT_AUTOREPLY__ENABLED=true` включает их).\n"
        ),
        "en": (
            "[yellow]Automatic replies are switched off[/yellow] "
            "(`TGAGENT_AUTOREPLY__ENABLED=true` turns them on).\n"
        ),
    },
    "cli_autoreply_empty": {
        "ru": "[dim]Нет чатов с активным автоответом.[/dim]",
        "en": "[dim]No chats are being answered automatically.[/dim]",
    },
    "cli_autoreply_table_title": {
        "ru": "Автоответы",
        "en": "Answering automatically",
    },
    "cli_autoreply_stopped_all": {
        "ru": "[green]Остановлено[/green] правил автоответа: {count}.",
        "en": "[green]Stopped[/green] {count} watch(es).",
    },
    "cli_autoreply_bad_chat_id": {
        "ru": "[red]Укажите числовой chat id[/red] — его можно посмотреть через `tgagent autoreply list`.",
        "en": "[red]Give the numeric chat id[/red] — `tgagent autoreply list` shows it.",
    },
    "cli_autoreply_not_found": {
        "ru": "[dim]Для чата {chat_id} автоответ не включён.[/dim]",
        "en": "[dim]Chat {chat_id} is not being answered automatically.[/dim]",
    },
    "cli_autoreply_stopped_one": {
        "ru": "[green]Автоответ остановлен[/green] для {target} (отправлено ответов: {count}).",
        "en": "[green]Stopped[/green] answering {target} after {count} repl(ies).",
    },
    "cli_plugins_empty": {
        "ru": "[dim]Нет доступных плагинов.[/dim]",
        "en": "[dim]No plugins available.[/dim]",
    },
    "cli_plugins_table_title": {
        "ru": "Плагины",
        "en": "Plugins",
    },
    "cli_plugins_trust_note": {
        "ru": (
            "[dim]Плагин выполняется внутри процесса агента с правами вашего аккаунта. "
            "См. docs/plugins.md.[/dim]"
        ),
        "en": (
            "[dim]A plugin runs inside the agent with your account's access. "
            "See docs/plugins.md.[/dim]"
        ),
    },
    "cli_plugins_install_disabled": {
        "ru": "[red]Установка плагинов отключена (`plugins.allow_install=false`).[/red]",
        "en": "[red]Installing plugins is disabled (`plugins.allow_install=false`).[/red]",
    },
    "cli_plugins_install_warning": {
        "ru": (
            "[yellow]Будет загружен код, который исполняется внутри агента с тем же "
            "доступом к аккаунту и ключам.[/yellow]"
        ),
        "en": (
            "[yellow]This fetches code that will run inside the agent, with the same "
            "access to your account and keys as the agent itself.[/yellow]"
        ),
    },
    "cli_plugins_install_prompt": {
        "ru": "Установить {url}?",
        "en": "Install {url}?",
    },
    "cli_plugins_left_alone": {
        "ru": "[dim]Отменено.[/dim]",
        "en": "[dim]Left alone.[/dim]",
    },
    "cli_plugins_installed": {
        "ru": (
            "[green]Установлен[/green] {name} {version} (коммит {ref}) — по умолчанию отключён."
        ),
        "en": ("[green]Installed[/green] {name} {version} (commit {ref}) — disabled by default."),
    },
    "cli_plugins_enable_hint": {
        "ru": (
            "Включение: `tgagent plugins toggle {name} --on` "
            "(и задайте `plugins.allow_third_party=true` для исполнения в процессе)."
        ),
        "en": (
            "Enable with `tgagent plugins toggle {name} --on` "
            "(and set `plugins.allow_third_party=true` to allow in-process execution)."
        ),
    },
    "cli_plugins_removed": {
        "ru": "[green]Удалён[/green] {name} вместе с файлами.",
        "en": "[green]Removed[/green] {name} and deleted its files.",
    },
    "cli_plugins_builtin_off": {
        "ru": "[green]Отключён[/green] {name} — встроенный плагин не удаляется с диска.",
        "en": (
            "[green]Switched off[/green] {name} — it ships with tgagent, so there "
            "is nothing to delete."
        ),
    },
    "cli_plugins_toggled": {
        "ru": "[green]{name}[/green]: состояние `{state}`.",
        "en": "[green]{name}[/green] is now {state}.",
    },
    "cli_plugins_config_set": {
        "ru": "[green]{name}[/green]: параметр `{key}` сохранён.",
        "en": "[green]{name}[/green]: {key} set.",
    },
    "cli_tasks_empty": {
        "ru": "[dim]Запланированных задач нет.[/dim]",
        "en": "[dim]No scheduled tasks.[/dim]",
    },
    "cli_tasks_title": {
        "ru": "Запланированные задачи",
        "en": "Scheduled tasks",
    },
    "cli_tasks_trigger_conflict": {
        "ru": "[red]Укажите ровно один параметр: --cron, --every или --once.[/red]",
        "en": "[red]Provide exactly one of --cron, --every, or --once.[/red]",
    },
    "cli_tasks_duplicate": {
        "ru": "[red]Задача с именем {name!r} уже существует.[/red]",
        "en": "[red]A task named {name!r} already exists.[/red]",
    },
    "cli_config_check_title": {
        "ru": "Проверка конфигурации",
        "en": "Configuration check",
    },
    "cli_config_col_check": {
        "ru": "Проверка",
        "en": "Check",
    },
    "cli_config_col_status": {
        "ru": "Статус",
        "en": "Status",
    },
    "cli_config_col_detail": {
        "ru": "Детали",
        "en": "Detail",
    },
    "cli_config_status_missing": {
        "ru": "[red]отсутствует (missing)[/red]",
        "en": "[red]missing[/red]",
    },
    "cli_config_status_warning": {
        "ru": "[yellow]внимание[/yellow]",
        "en": "[yellow]warning[/yellow]",
    },
    "cli_config_policy_title": {
        "ru": "Политика доступа",
        "en": "Permission policy",
    },
    "cli_config_policy_explain_title": {
        "ru": "Разбор политики метода",
        "en": "Policy explanation",
    },
    "cli_audit_empty": {
        "ru": "[dim]Записей аудита пока нет.[/dim]",
        "en": "[dim]No audit entries yet.[/dim]",
    },
    "cli_audit_title": {
        "ru": "Журнал аудита",
        "en": "Audit log",
    },
    "cli_health_not_ready_missing": {
        "ru": "[red]Не готов:[/red] маркер готовности отсутствует по пути {path}",
        "en": "[red]Not ready:[/red] readiness marker missing at {path}",
    },
    "cli_health_not_ready_error": {
        "ru": "[red]Не готов:[/red] {error}",
        "en": "[red]Not ready:[/red] {error}",
    },
    "cli_backup_error": {
        "ru": "[red]Ошибка резервного копирования:[/red] {error}",
        "en": "[red]Backup error:[/red] {error}",
    },
    "cli_backup_ok": {
        "ru": "[green]Резервная копия создана:[/green] {output} ({count} файлов)",
        "en": "[green]Backup created:[/green] {output} ({count} files)",
    },
    "cli_restore_error": {
        "ru": "[red]Ошибка восстановления:[/red] {error}",
        "en": "[red]Restore error:[/red] {error}",
    },
    "cli_restore_ok": {
        "ru": "[green]Данные восстановлены в {destination}:[/green] {count} файлов",
        "en": "[green]Data restored to {destination}:[/green] {count} files",
    },
    "cli_session_enc_error": {
        "ru": "[red]Ошибка миграции сессии:[/red] {error}",
        "en": "[red]Session migration error:[/red] {error}",
    },
    "cli_session_enc_ok": {
        "ru": "[green]Сессия зашифрована:[/green] {vault_path} (снимок отката: {rollback_path})",
        "en": "[green]Session encrypted:[/green] {vault_path} (rollback snapshot: {rollback_path})",
    },
    "cli_rotate_key_prompt": {
        "ru": "Введите кодовую фразу для recovery-пакета",
        "en": "Enter passphrase for the recovery bundle",
    },
    "cli_rotate_key_error": {
        "ru": "[red]Ошибка ротации ключа:[/red] {error}",
        "en": "[red]Key rotation error:[/red] {error}",
    },
    "cli_rotate_key_ok": {
        "ru": "[green]Мастер-ключ обновлён[/green] (перешифровано файлов: {count}).",
        "en": "[green]Master key rotated[/green] (re-encrypted files: {count}).",
    },
    "account_paused": {
        "ru": "Аккаунт {account_id} приостановлен.",
        "en": "Account {account_id} paused.",
    },
    "account_resumed": {
        "ru": "Аккаунт {account_id} возобновлён.",
        "en": "Account {account_id} resumed.",
    },
    "account_updated": {
        "ru": "Настройки аккаунта {account_id} обновлены.",
        "en": "Account {account_id} settings updated.",
    },
    "cli_accounts_empty": {
        "ru": "Профили аккаунтов не настроены.",
        "en": "No account profiles configured.",
    },
    "cli_storage_export_ok": {
        "ru": "[green]Снимок хранилища экспортирован:[/green] {path}",
        "en": "[green]Storage snapshot exported:[/green] {path}",
    },
    "cli_storage_import_ok": {
        "ru": "[green]Снимок хранилища импортирован[/green] (rollback: {rollback}).",
        "en": "[green]Storage snapshot imported[/green] (rollback: {rollback}).",
    },
    "cli_storage_rollback_ok": {
        "ru": "[green]Хранилище восстановлено из rollback-снимка:[/green] {path}",
        "en": "[green]Storage rolled back from snapshot:[/green] {path}",
    },
    "run_started": {
        "ru": "Запуск {run_id} поставлен в очередь.",
        "en": "Run {run_id} started.",
    },
    "auth_session_created": {
        "ru": "Сессия администратора открыта.",
        "en": "Administrator session created.",
    },
    "auth_session_closed": {
        "ru": "Сессия администратора завершена.",
        "en": "Administrator session closed.",
    },
}


def catalog_keys() -> frozenset[str]:
    """Return all translation keys defined in the backend admin catalog."""
    return frozenset(_CATALOG)


def missing_translations() -> dict[AdminLocale, list[str]]:
    """Return missing or blank translations per supported admin locale."""
    missing: dict[AdminLocale, list[str]] = {"ru": [], "en": []}
    for key, entries in sorted(_CATALOG.items()):
        for loc in ("ru", "en"):
            value = entries.get(loc)
            if not isinstance(value, str) or not value.strip():
                missing[loc].append(key)
    return missing


def localize(code: str, locale: AdminLocale = DEFAULT_ADMIN_LOCALE, /, **kwargs: Any) -> str:
    """Return the localized message for *code* without English fallback for Russian."""
    entry = _CATALOG.get(code)
    if entry is None:
        return _CATALOG["internal_error"][locale]
    text = entry[locale]
    if kwargs:
        return text.format(**kwargs)
    return text


__all__ = [
    "DEFAULT_ADMIN_LOCALE",
    "VALID_ADMIN_LOCALES",
    "AdminLocale",
    "catalog_keys",
    "localize",
    "missing_translations",
    "normalize_admin_locale",
]
