import type { AdminLocale } from "../types/api";

export interface Messages {
  appTitle: string;
  appSubtitle: string;
  skipToContent: string;
  navLabel: string;
  navOverview: string;
  navChat: string;
  navGovernance: string;
  navOperations: string;
  navProfiles: string;
  navSubscriptions: string;
  navMemory: string;
  stateLive: string;
  stateOffline: string;
  stateHalted: string;
  stateDegraded: string;
  connectionOnlineLabel: string;
  connectionOfflineLabel: string;
  refresh: string;
  emergencyStop: string;
  confirmStopPrompt: string;
  confirmStopButton: string;
  cancelButton: string;
  localeSwitchLabel: string;
  themeSwitchLabel: string;
  themeAmoled: string;
  themeDark: string;
  themeLight: string;
  sidebarCollapse: string;
  sidebarExpand: string;
  signOut: string;
  authBadge: string;
  authHeroTitle: string;
  authHeroSubtitle: string;
  authFeatureMemoryTitle: string;
  authFeatureMemoryDesc: string;
  authFeaturePolicyTitle: string;
  authFeaturePolicyDesc: string;
  authFeatureLoopbackTitle: string;
  authFeatureLoopbackDesc: string;
  authModeBearer: string;
  authModeCookie: string;
  authShowSecret: string;
  authHideSecret: string;
  authTitle: string;
  authDescription: string;
  authTokenLabel: string;
  authTokenPlaceholder: string;
  authCsrfLabel: string;
  authSubmit: string;
  authCookieMode: string;
  authNoStorageNotice: string;
  loading: string;
  offlineBanner: string;
  errorPrefix: string;
  emptyItems: string;
  actorRole: string;
  healthComponentsTitle: string;
  approvalsTitle: string;
  approveAction: string;
  denyAction: string;
  statusPending: string;
  statusApproved: string;
  statusDenied: string;
  consentsTitle: string;
  revokeAction: string;
  consentActive: string;
  consentRevoked: string;
  budgetsTitle: string;
  budgetsProvider: string;
  budgetsModel: string;
  budgetsTokens: string;
  budgetsRequests: string;
  profilesTitle: string;
  subscriptionsTitle: string;
  subscriptionEnabled: string;
  subscriptionPaused: string;
  notificationsTitle: string;
  reconcileSent: string;
  memoryTitle: string;
  memoryQuarantined: string;
  auditTitle: string;
  auditFilterPlaceholder: string;
  actionSucceeded: string;
  chatTitle: string;
  chatPromptLabel: string;
  chatPromptPlaceholder: string;
  chatSend: string;
  chatSending: string;
  chatNewConversation: string;
  chatHistoryTitle: string;
  chatEventsTitle: string;
  chatConfirmationRequired: string;
  jobsTitle: string;
  jobNameLabel: string;
  jobPromptLabel: string;
  jobScheduleLabel: string;
  jobCreateAction: string;
  jobEnableAction: string;
  jobDisableAction: string;
  jobDeleteAction: string;
  settingsTitle: string;
  settingsLocaleLabel: string;
  settingsModelLabel: string;
  settingsSaveAction: string;
  settingsSecretMaskedNotice: string;
  accountsTitle: string;
  accountActiveLabel: string;
  accountPauseAction: string;
  accountResumeAction: string;
  subscriptionCreateTitle: string;
  subscriptionChatIdLabel: string;
  subscriptionEventTypeLabel: string;
  subscriptionCreateAction: string;
  subscriptionPauseAction: string;
  subscriptionResumeAction: string;
  profileCreateTitle: string;
  profileIdLabel: string;
  profileNameLabel: string;
  profileCreateAction: string;
  accentLabel: string;
  densityLabel: string;
  densityComfortable: string;
  densityCompact: string;
  chatSearchPlaceholder: string;
  chatSseLive: string;
  chatToolInspector: string;
  chatNoMessages: string;
  policyTitle: string;
  policyReadOnly: string;
  policyDefaultTier: string;
  policyAllow: string;
  policyConfirm: string;
  policyDeny: string;
  policyReset: string;
  policyChatOverride: string;
  pluginsTitle: string;
  pluginEnabled: string;
  pluginDisabled: string;
  pluginEnableAction: string;
  pluginDisableAction: string;
  pluginTools: string;
  pluginMissingReqs: string;
  llmProviderLabel: string;
  llmBaseUrlLabel: string;
  llmApiKeyLabel: string;
  llmApiKeySet: string;
  llmApiKeyNotSet: string;
  logsTitle: string;
  logsOnlyErrors: string;
  logsAllEvents: string;
  memoryDeleteAction: string;
  memoryResetSummaryAction: string;
  personaRolePromptLabel: string;
  personaStyleRulesLabel: string;
  personaToneLabel: string;
  personaExamplesTitle: string;
  personaExampleUserLabel: string;
  personaExampleAssistantLabel: string;
  personaAddExampleAction: string;
  personaDeleteExampleAction: string;
  appearanceLabel: string;
  roleOwner: string;
  roleOperator: string;
  roleViewer: string;
  subsystemTelegram: string;
  subsystemScheduler: string;
  subsystemLive: string;
  subsystemOffline: string;
  chatTelegramPrefix: string;
  chatPrivateUntitled: string;
  budgetUnlimited: string;
}

export const MESSAGES: Record<AdminLocale, Messages> = {
  ru: {
    appTitle: "TGAGENT Next",
    appSubtitle: "Локальная консоль управления",
    skipToContent: "Перейти к основному содержимому",
    navLabel: "Разделы панели управления",
    navOverview: "Обзор и здоровье",
    navChat: "Чат и запуски",
    navGovernance: "Одобрения и согласия",
    navOperations: "Задачи и настройки",
    navProfiles: "Профили и бюджеты",
    navSubscriptions: "Подписки и уведомления",
    navMemory: "Память и аудит",
    stateLive: "В сети (Live)",
    stateOffline: "Офлайн",
    stateHalted: "Остановлен",
    stateDegraded: "Ограничен",
    connectionOnlineLabel: "Связь с Admin API активна",
    connectionOfflineLabel: "Нет связи с Admin API — показаны последние данные",
    refresh: "Обновить",
    emergencyStop: "Аварийный стоп",
    confirmStopPrompt: "Остановить активные задачи, подписки и перевести систему в режим HALT?",
    confirmStopButton: "Подтвердить стоп",
    cancelButton: "Отмена",
    localeSwitchLabel: "Переключить язык интерфейса",
    themeSwitchLabel: "Переключить тему оформления",
    themeAmoled: "AMOLED",
    themeDark: "Тёмная",
    themeLight: "Светлая",
    sidebarCollapse: "Свернуть боковое меню",
    sidebarExpand: "Развернуть боковое меню",
    signOut: "Выйти",
    authBadge: "Локальная консоль · Zero-Storage Auth",
    authHeroTitle: "Безопасное управление TGAGENT Next",
    authHeroSubtitle:
      "Единая панель контроля запусков, одобрений, бюджетов и подключённых аккаунтов Telegram.",
    authFeatureMemoryTitle: "Токены только в памяти",
    authFeatureMemoryDesc:
      "Секреты не сохраняются в localStorage, sessionStorage или HTML-разметке.",
    authFeaturePolicyTitle: "Детерминированные политики",
    authFeaturePolicyDesc:
      "Любое внешнее действие проходит PermissionEngine, согласия и Emergency Stop.",
    authFeatureLoopbackTitle: "Изолированный контур",
    authFeatureLoopbackDesc:
      "Loopback 127.0.0.1 по умолчанию, строгий CSP и cookie-сессии с CSRF-защитой.",
    authModeBearer: "Bearer-токен",
    authModeCookie: "Cookie + CSRF",
    authShowSecret: "Показать токен",
    authHideSecret: "Скрыть токен",
    authTitle: "Вход в консоль администратора",
    authDescription:
      "Введите токен доступа администратора или используйте серверную HttpOnly-сессию с CSRF-токеном.",
    authTokenLabel: "Bearer-токен (только в памяти)",
    authTokenPlaceholder: "Введите токен администратора",
    authCsrfLabel: "CSRF-токен (для cookie-сессии)",
    authSubmit: "Подключиться",
    authCookieMode: "Использовать cookie-сессию",
    authNoStorageNotice:
      "Токены никогда не сохраняются в HTML, localStorage или sessionStorage.",
    loading: "Загрузка состояния...",
    offlineBanner: "Сервер недоступен или вернул ошибку сети.",
    errorPrefix: "Ошибка",
    emptyItems: "Нет записей для отображения.",
    actorRole: "Роль",
    healthComponentsTitle: "Состояние подсистем (R09)",
    approvalsTitle: "Запросы на подтверждение",
    approveAction: "Одобрить",
    denyAction: "Отклонить",
    statusPending: "Ожидает",
    statusApproved: "Одобрено",
    statusDenied: "Отклонено",
    consentsTitle: "Согласия пользователей",
    revokeAction: "Отозвать",
    consentActive: "Активно",
    consentRevoked: "Отозвано",
    budgetsTitle: "Бюджеты моделей",
    budgetsProvider: "Провайдер",
    budgetsModel: "Модель",
    budgetsTokens: "Токены",
    budgetsRequests: "Запросы",
    profilesTitle: "Профили и персоны",
    subscriptionsTitle: "Подписки на события",
    subscriptionEnabled: "Активна",
    subscriptionPaused: "На паузе",
    notificationsTitle: "Исходящие уведомления",
    reconcileSent: "Подтвердить отправку",
    memoryTitle: "Память агента",
    memoryQuarantined: "Карантин",
    auditTitle: "Журнал аудита",
    auditFilterPlaceholder: "Фильтр по методу или параметрам...",
    actionSucceeded: "Действие выполнено",
    chatTitle: "Интерактивный чат и запуски",
    chatPromptLabel: "Запрос агенту",
    chatPromptPlaceholder: "Опишите задачу для агента...",
    chatSend: "Запустить",
    chatSending: "Выполняется...",
    chatNewConversation: "Новый диалог",
    chatHistoryTitle: "История диалога",
    chatEventsTitle: "События выполнения",
    chatConfirmationRequired: "Требуется подтверждение действия",
    jobsTitle: "Задачи планировщика",
    jobNameLabel: "Имя задачи",
    jobPromptLabel: "Промпт задачи",
    jobScheduleLabel: "Расписание (cron или интервал)",
    jobCreateAction: "Создать задачу",
    jobEnableAction: "Включить",
    jobDisableAction: "Отключить",
    jobDeleteAction: "Удалить",
    settingsTitle: "Настройки и политика",
    settingsLocaleLabel: "Язык админ-интерфейса",
    settingsModelLabel: "Модель LLM",
    settingsSaveAction: "Сохранить настройки",
    settingsSecretMaskedNotice: "Секреты защищены в режиме write-only и не отображаются.",
    accountsTitle: "Аккаунты Telegram",
    accountActiveLabel: "Аккаунт",
    accountPauseAction: "Пауза",
    accountResumeAction: "Возобновить",
    subscriptionCreateTitle: "Новая подписка",
    subscriptionChatIdLabel: "ID чата",
    subscriptionEventTypeLabel: "Тип события",
    subscriptionCreateAction: "Добавить подписку",
    subscriptionPauseAction: "Пауза",
    subscriptionResumeAction: "Возобновить",
    profileCreateTitle: "Новый профиль персоны",
    profileIdLabel: "ID профиля",
    profileNameLabel: "Название",
    profileCreateAction: "Создать профиль",
    accentLabel: "Акцент",
    densityLabel: "Плотность",
    densityComfortable: "Обычная",
    densityCompact: "Компактная",
    chatSearchPlaceholder: "Поиск диалога...",
    chatSseLive: "Live SSE",
    chatToolInspector: "Инспектор вызовов инструментов",
    chatNoMessages: "Выберите диалог слева или запустите новый запрос.",
    policyTitle: "Матрица политик (PermissionEngine)",
    policyReadOnly: "Режим только чтения",
    policyDefaultTier: "По уровню риска",
    policyAllow: "Разрешить",
    policyConfirm: "Подтверждать",
    policyDeny: "Запретить",
    policyReset: "Сброс",
    policyChatOverride: "Override",
    pluginsTitle: "Каталог плагинов и инструментов",
    pluginEnabled: "Включён",
    pluginDisabled: "Отключён",
    pluginEnableAction: "Включить",
    pluginDisableAction: "Отключить",
    pluginTools: "Инструменты",
    pluginMissingReqs: "Отсутствуют зависимости",
    llmProviderLabel: "Провайдер LLM",
    llmBaseUrlLabel: "Base URL (опционально)",
    llmApiKeyLabel: "Новый API-ключ (write-only)",
    llmApiKeySet: "Ключ установлен",
    llmApiKeyNotSet: "Ключ не задан",
    logsTitle: "Структурированные логи и диагностика",
    logsOnlyErrors: "Только ошибки",
    logsAllEvents: "Все события",
    memoryDeleteAction: "Удалить факт",
    memoryResetSummaryAction: "Сбросить сводку",
    personaRolePromptLabel: "Описание роли",
    personaStyleRulesLabel: "Правила стиля",
    personaToneLabel: "Тон",
    personaExamplesTitle: "Примеры ответов персоны",
    personaExampleUserLabel: "Запрос пользователя",
    personaExampleAssistantLabel: "Ответ ассистента",
    personaAddExampleAction: "Добавить пример",
    personaDeleteExampleAction: "Удалить",
    appearanceLabel: "Оформление",
    roleOwner: "Владелец",
    roleOperator: "Оператор",
    roleViewer: "Наблюдатель",
    subsystemTelegram: "Telegram-клиент",
    subsystemScheduler: "Планировщик задач",
    subsystemLive: "Активен",
    subsystemOffline: "Офлайн",
    chatTelegramPrefix: "Telegram",
    chatPrivateUntitled: "Личный чат",
    budgetUnlimited: "Без лимита",
  },
  en: {
    appTitle: "TGAGENT Next",
    appSubtitle: "Local Admin Console",
    skipToContent: "Skip to main content",
    navLabel: "Dashboard sections",
    navOverview: "Overview & Health",
    navChat: "Chat & Runs",
    navGovernance: "Approvals & Consent",
    navOperations: "Jobs & Settings",
    navProfiles: "Profiles & Budgets",
    navSubscriptions: "Subscriptions & Outbox",
    navMemory: "Memory & Audit",
    stateLive: "Live",
    stateOffline: "Offline",
    stateHalted: "Halted",
    stateDegraded: "Degraded",
    connectionOnlineLabel: "Admin API connected",
    connectionOfflineLabel: "Admin API unreachable — showing last known state",
    refresh: "Refresh",
    emergencyStop: "Emergency Stop",
    confirmStopPrompt: "Halt runtime permissions and pause all active tasks and subscriptions?",
    confirmStopButton: "Confirm Stop",
    cancelButton: "Cancel",
    localeSwitchLabel: "Switch interface language",
    themeSwitchLabel: "Switch color theme",
    themeAmoled: "AMOLED",
    themeDark: "Dark",
    themeLight: "Light",
    sidebarCollapse: "Collapse sidebar",
    sidebarExpand: "Expand sidebar",
    signOut: "Sign out",
    authBadge: "Local Console · Zero-Storage Auth",
    authHeroTitle: "Secure Control for TGAGENT Next",
    authHeroSubtitle:
      "Unified operational console for agent runs, approvals, budgets, and Telegram accounts.",
    authFeatureMemoryTitle: "In-Memory Credentials",
    authFeatureMemoryDesc:
      "Tokens never touch localStorage, sessionStorage, or rendered HTML.",
    authFeaturePolicyTitle: "Deterministic Governance",
    authFeaturePolicyDesc:
      "Every external action passes PermissionEngine, consent gates, and Emergency Stop.",
    authFeatureLoopbackTitle: "Isolated Security Boundary",
    authFeatureLoopbackDesc:
      "Loopback 127.0.0.1 by default, strict CSP, and CSRF-protected cookie sessions.",
    authModeBearer: "Bearer Token",
    authModeCookie: "Cookie + CSRF",
    authShowSecret: "Show token",
    authHideSecret: "Hide token",
    authTitle: "Administrator Sign-In",
    authDescription:
      "Provide an administrator bearer token or use an HttpOnly cookie session with CSRF token.",
    authTokenLabel: "Bearer token (in-memory only)",
    authTokenPlaceholder: "Enter administrator token",
    authCsrfLabel: "CSRF token (for cookie sessions)",
    authSubmit: "Connect",
    authCookieMode: "Use cookie session",
    authNoStorageNotice:
      "Tokens are never persisted in HTML, localStorage, or sessionStorage.",
    loading: "Loading state...",
    offlineBanner: "Server is unreachable or returned a network error.",
    errorPrefix: "Error",
    emptyItems: "No items to display.",
    actorRole: "Role",
    healthComponentsTitle: "Subsystem Health (R09)",
    approvalsTitle: "Pending Approvals",
    approveAction: "Approve",
    denyAction: "Deny",
    statusPending: "Pending",
    statusApproved: "Approved",
    statusDenied: "Denied",
    consentsTitle: "Consent Records",
    revokeAction: "Revoke",
    consentActive: "Active",
    consentRevoked: "Revoked",
    budgetsTitle: "Model Budgets",
    budgetsProvider: "Provider",
    budgetsModel: "Model",
    budgetsTokens: "Tokens",
    budgetsRequests: "Requests",
    profilesTitle: "Profiles & Personas",
    subscriptionsTitle: "Event Subscriptions",
    subscriptionEnabled: "Enabled",
    subscriptionPaused: "Paused",
    notificationsTitle: "Owner Notifications",
    reconcileSent: "Confirm Sent",
    memoryTitle: "Agent Memory",
    memoryQuarantined: "Quarantined",
    auditTitle: "Audit Log",
    auditFilterPlaceholder: "Filter by method or details...",
    actionSucceeded: "Action completed",
    chatTitle: "Interactive Chat & Runs",
    chatPromptLabel: "Prompt for agent",
    chatPromptPlaceholder: "Describe the task for the agent...",
    chatSend: "Run",
    chatSending: "Running...",
    chatNewConversation: "New conversation",
    chatHistoryTitle: "Conversation History",
    chatEventsTitle: "Run Events",
    chatConfirmationRequired: "Action Confirmation Required",
    jobsTitle: "Scheduler Jobs",
    jobNameLabel: "Job name",
    jobPromptLabel: "Job prompt",
    jobScheduleLabel: "Schedule (cron or interval)",
    jobCreateAction: "Create Job",
    jobEnableAction: "Enable",
    jobDisableAction: "Disable",
    jobDeleteAction: "Delete",
    settingsTitle: "Settings & Policy",
    settingsLocaleLabel: "Admin UI Locale",
    settingsModelLabel: "LLM Model",
    settingsSaveAction: "Save Settings",
    settingsSecretMaskedNotice: "Secrets are write-only and never exposed in responses.",
    accountsTitle: "Telegram Accounts",
    accountActiveLabel: "Account",
    accountPauseAction: "Pause",
    accountResumeAction: "Resume",
    subscriptionCreateTitle: "New Subscription",
    subscriptionChatIdLabel: "Chat ID",
    subscriptionEventTypeLabel: "Event type",
    subscriptionCreateAction: "Add Subscription",
    subscriptionPauseAction: "Pause",
    subscriptionResumeAction: "Resume",
    profileCreateTitle: "New Persona Profile",
    profileIdLabel: "Profile ID",
    profileNameLabel: "Name",
    profileCreateAction: "Create Profile",
    accentLabel: "Accent",
    densityLabel: "Density",
    densityComfortable: "Comfortable",
    densityCompact: "Compact",
    chatSearchPlaceholder: "Filter conversations...",
    chatSseLive: "Live SSE",
    chatToolInspector: "Tool-call inspector",
    chatNoMessages: "Select a conversation or start a new run.",
    policyTitle: "Policy Matrix (PermissionEngine)",
    policyReadOnly: "Read-only mode",
    policyDefaultTier: "Tier default",
    policyAllow: "Allow",
    policyConfirm: "Confirm",
    policyDeny: "Deny",
    policyReset: "Reset",
    policyChatOverride: "Override",
    pluginsTitle: "Plugins & Tools Catalog",
    pluginEnabled: "Enabled",
    pluginDisabled: "Disabled",
    pluginEnableAction: "Enable",
    pluginDisableAction: "Disable",
    pluginTools: "Tools",
    pluginMissingReqs: "Missing requirements",
    llmProviderLabel: "LLM Provider",
    llmBaseUrlLabel: "Base URL (optional)",
    llmApiKeyLabel: "New API Key (write-only)",
    llmApiKeySet: "Key configured",
    llmApiKeyNotSet: "Key not set",
    logsTitle: "Structured Logs & Diagnostics",
    logsOnlyErrors: "Errors only",
    logsAllEvents: "All events",
    memoryDeleteAction: "Delete fact",
    memoryResetSummaryAction: "Reset summary",
    personaRolePromptLabel: "Role description",
    personaStyleRulesLabel: "Style rules",
    personaToneLabel: "Tone",
    personaExamplesTitle: "Persona Examples",
    personaExampleUserLabel: "User input",
    personaExampleAssistantLabel: "Assistant reply",
    personaAddExampleAction: "Add Example",
    personaDeleteExampleAction: "Remove",
    appearanceLabel: "Appearance",
    roleOwner: "Owner",
    roleOperator: "Operator",
    roleViewer: "Viewer",
    subsystemTelegram: "Telegram Client",
    subsystemScheduler: "Task Scheduler",
    subsystemLive: "Active",
    subsystemOffline: "Offline",
    chatTelegramPrefix: "Telegram",
    chatPrivateUntitled: "Private chat",
    budgetUnlimited: "Unlimited",
  },
};
