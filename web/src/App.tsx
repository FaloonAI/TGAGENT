import {
  Activity,
  Bell,
  Bot,
  Database,
  Globe,
  LogOut,
  MessageSquare,
  Moon,
  OctagonAlert,
  Palette,
  PanelLeftClose,
  PanelLeftOpen,
  RefreshCw,
  Settings,
  ShieldCheck,
  Smartphone,
  Sun,
  Users,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import { AdminApiClient, ApiClientError, type AuthCredentials } from "./api/client";
import { AuthGate } from "./components/AuthGate";
import { ChatWorkspace } from "./components/ChatWorkspace";
import { DashboardPanels } from "./components/DashboardPanels";
import { OperationsPanels } from "./components/OperationsPanels";
import { MESSAGES } from "./i18n/messages";
import type {
  AccentPreset,
  AdminLocale,
  DashboardSnapshot,
  NavSection,
  ThemeMode,
  UiDensity,
} from "./types/api";

function readUiPref<T extends string>(key: string, allowed: readonly T[], fallback: T): T {
  try {
    const val = window.localStorage.getItem(key) as T | null;
    return val && allowed.includes(val) ? val : fallback;
  } catch {
    return fallback;
  }
}

function saveUiPref(key: string, value: string): void {
  try {
    window.localStorage.setItem(key, value);
  } catch {
    // Ignore storage errors in restricted environments
  }
}

interface AppProps {
  client?: AdminApiClient;
  initialAuth?: AuthCredentials | null;
  initialLocale?: AdminLocale;
}

export function App({
  client: injectedClient,
  initialAuth = null,
  initialLocale = "ru",
}: AppProps) {
  const client = useMemo(() => injectedClient ?? new AdminApiClient(), [injectedClient]);
  const [locale, setLocale] = useState<AdminLocale>(initialLocale);
  const [theme, setTheme] = useState<ThemeMode>(() =>
    readUiPref<ThemeMode>("tgagent.ui.theme", ["amoled", "dark", "light"], "dark")
  );
  const [accent, setAccent] = useState<AccentPreset>(() =>
    readUiPref<AccentPreset>("tgagent.ui.accent", ["teal", "indigo", "emerald", "amber"], "teal")
  );
  const [density, setDensity] = useState<UiDensity>(() =>
    readUiPref<UiDensity>("tgagent.ui.density", ["comfortable", "compact"], "comfortable")
  );
  const [auth, setAuth] = useState<AuthCredentials | null>(initialAuth);
  const [section, setSection] = useState<NavSection>("overview");
  const [sidebarCollapsed, setSidebarCollapsed] = useState<boolean>(false);
  const [appearanceOpen, setAppearanceOpen] = useState<boolean>(false);
  const [activeAccount, setActiveAccount] = useState<string>("default");
  const [snapshot, setSnapshot] = useState<DashboardSnapshot | null>(null);
  const [isOnline, setIsOnline] = useState<boolean>(true);
  const [loading, setLoading] = useState<boolean>(false);
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const [confirmStop, setConfirmStop] = useState<boolean>(false);
  const [errorText, setErrorText] = useState<string | null>(null);
  const [liveAnnouncement, setLiveAnnouncement] = useState<string>("");

  const t = MESSAGES[locale];

  useEffect(() => {
    document.documentElement.lang = locale;
  }, [locale]);

  useEffect(() => {
    document.documentElement.setAttribute("data-theme", theme);
  }, [theme]);

  useEffect(() => {
    document.documentElement.setAttribute("data-accent", accent);
  }, [accent]);

  useEffect(() => {
    document.documentElement.setAttribute("data-density", density);
  }, [density]);

  const refresh = useCallback(
    async (activeAuth: AuthCredentials, activeLocale: AdminLocale) => {
      setLoading(true);
      try {
        const next = await client.fetchSnapshot(activeAuth, activeLocale);
        setSnapshot(next);
        setIsOnline(true);
        setErrorText(null);
      } catch (err) {
        if (err instanceof ApiClientError) {
          setErrorText(`${t.errorPrefix} [${err.code}]: ${err.message}`);
          if (err.status === 401) {
            setAuth(null);
            setSnapshot(null);
          }
        } else {
          setIsOnline(false);
          setErrorText(t.offlineBanner);
        }
      } finally {
        setLoading(false);
      }
    },
    [client, t.errorPrefix, t.offlineBanner]
  );

  useEffect(() => {
    if (auth) {
      void refresh(auth, locale);
    }
  }, [auth, locale, refresh]);

  const runMutation = async (key: string, fn: () => Promise<{ message: string }>) => {
    if (!auth) return;
    setBusyKey(key);
    try {
      const res = await fn();
      setLiveAnnouncement(res.message || t.actionSucceeded);
      setErrorText(null);
      await refresh(auth, locale);
    } catch (err) {
      if (err instanceof ApiClientError) {
        setErrorText(`${t.errorPrefix} [${err.code}]: ${err.message}`);
      } else {
        setIsOnline(false);
        setErrorText(t.offlineBanner);
      }
    } finally {
      setBusyKey(null);
    }
  };

  const statusMode = snapshot?.status.status?.mode;
  const isConnected = snapshot?.status.status?.connected ?? false;
  const isHalted = snapshot?.status.status?.halted || statusMode === "halted";

  const connectionBadge = !isOnline
    ? { label: t.stateOffline, cls: "badge-danger", desc: t.connectionOfflineLabel }
    : isHalted
      ? { label: t.stateHalted, cls: "badge-danger", desc: t.connectionOnlineLabel }
      : isConnected && statusMode === "live"
        ? { label: t.stateLive, cls: "badge-live", desc: t.connectionOnlineLabel }
        : { label: t.stateOffline, cls: "badge-warn", desc: t.connectionOnlineLabel };

  const navItems: Array<{ id: NavSection; label: string; icon: ReactNode }> = [
    { id: "overview", label: t.navOverview, icon: <Activity size={15} aria-hidden="true" /> },
    { id: "chat", label: t.navChat, icon: <MessageSquare size={15} aria-hidden="true" /> },
    { id: "governance", label: t.navGovernance, icon: <ShieldCheck size={15} aria-hidden="true" /> },
    { id: "operations", label: t.navOperations, icon: <Settings size={15} aria-hidden="true" /> },
    { id: "profiles", label: t.navProfiles, icon: <Users size={15} aria-hidden="true" /> },
    { id: "subscriptions", label: t.navSubscriptions, icon: <Bell size={15} aria-hidden="true" /> },
    { id: "memory", label: t.navMemory, icon: <Database size={15} aria-hidden="true" /> },
  ];

  const themeOptions: Array<{ id: ThemeMode; label: string; icon: ReactNode }> = [
    { id: "amoled", label: t.themeAmoled, icon: <Smartphone size={13} aria-hidden="true" /> },
    { id: "dark", label: t.themeDark, icon: <Moon size={13} aria-hidden="true" /> },
    { id: "light", label: t.themeLight, icon: <Sun size={13} aria-hidden="true" /> },
  ];

  const themeSwitcher = (
    <div className="theme-segmented" role="group" aria-label={t.themeSwitchLabel}>
      {themeOptions.map((option) => (
        <button
          key={option.id}
          type="button"
          className="theme-option"
          aria-pressed={theme === option.id}
          onClick={() => setTheme(option.id)}
        >
          {option.icon}
          {option.label}
        </button>
      ))}
    </div>
  );

  const localeSwitcher = (
    <button
      type="button"
      className="btn"
      aria-label={t.localeSwitchLabel}
      onClick={() => setLocale((prev) => (prev === "ru" ? "en" : "ru"))}
    >
      <Globe size={14} aria-hidden="true" />
      {locale === "ru" ? "EN" : "RU"}
    </button>
  );

  if (!auth) {
    return (
      <div className="auth-shell">
        <a href="#main-content" className="skip-link">
          {t.skipToContent}
        </a>

        <header className="auth-topbar">
          <div className="sidebar-brand">
            <div className="brand-mark" aria-hidden="true">
              <Bot size={18} />
            </div>
            <div>
              <h1 className="topbar-title">{t.appTitle}</h1>
              <div className="topbar-subtitle">{t.appSubtitle}</div>
            </div>
          </div>
          <div className="topbar-controls">
            {localeSwitcher}
            {themeSwitcher}
          </div>
        </header>

        <div className="sr-only" role="status" aria-live="polite">
          {liveAnnouncement}
        </div>

        <AuthGate
          t={t}
          errorText={errorText}
          onConnect={(creds) => {
            setErrorText(null);
            setAuth(creds);
          }}
        />
      </div>
    );
  }

  return (
    <div className={sidebarCollapsed ? "app-frame is-collapsed" : "app-frame"}>
      <a href="#main-content" className="skip-link">
        {t.skipToContent}
      </a>

      <aside className={sidebarCollapsed ? "sidebar is-collapsed" : "sidebar"}>
        <div className="sidebar-header">
          <div className="sidebar-brand">
            <div className="brand-mark" aria-hidden="true">
              <Bot size={18} />
            </div>
            {!sidebarCollapsed ? (
              <div style={{ minWidth: 0 }}>
                <h1 className="topbar-title">{t.appTitle}</h1>
              </div>
            ) : null}
          </div>
          <button
            type="button"
            className="sidebar-toggle"
            aria-expanded={!sidebarCollapsed}
            aria-label={sidebarCollapsed ? t.sidebarExpand : t.sidebarCollapse}
            title={sidebarCollapsed ? t.sidebarExpand : t.sidebarCollapse}
            onClick={() => setSidebarCollapsed((prev) => !prev)}
          >
            {sidebarCollapsed ? (
              <PanelLeftOpen size={15} aria-hidden="true" />
            ) : (
              <PanelLeftClose size={15} aria-hidden="true" />
            )}
          </button>
        </div>

        <nav className="sidebar-nav" aria-label={t.navLabel}>
          {navItems.map((item) => (
            <button
              key={item.id}
              type="button"
              className="nav-item"
              aria-current={section === item.id ? "page" : undefined}
              aria-label={item.label}
              title={sidebarCollapsed ? item.label : undefined}
              onClick={() => setSection(item.id)}
            >
              <span className="nav-icon-badge">{item.icon}</span>
              {!sidebarCollapsed ? (
                <span className="nav-label-text">{item.label}</span>
              ) : null}
            </button>
          ))}
        </nav>
      </aside>

      <div className="shell-main">
        <header className="topbar">
          <div className="topbar-status-group">
            <span
              className={`badge ${connectionBadge.cls}`}
              title={connectionBadge.desc}
              aria-label={connectionBadge.desc}
            >
              {connectionBadge.label}
            </span>
            <span className="topbar-subtitle">{t.appSubtitle}</span>
          </div>

          <div className="topbar-controls">
            {snapshot && snapshot.accounts.length > 0 ? (
              <select
                className="select"
                aria-label={t.accountActiveLabel}
                value={activeAccount}
                onChange={(e) => setActiveAccount(e.target.value)}
              >
                {snapshot.accounts.map((acct) => (
                  <option key={acct.account_id} value={acct.account_id}>
                    {acct.account_id}
                  </option>
                ))}
              </select>
            ) : null}
            {localeSwitcher}
            <div className="appearance-wrap">
              <button
                type="button"
                className="btn"
                aria-expanded={appearanceOpen}
                aria-label={t.appearanceLabel}
                onClick={() => setAppearanceOpen((prev) => !prev)}
              >
                <Palette size={14} aria-hidden="true" />
                {t.appearanceLabel}
              </button>
              {appearanceOpen ? (
                <div className="appearance-popover" role="dialog" aria-label={t.appearanceLabel}>
                  <div className="appearance-row">
                    <span className="appearance-label">{t.themeSwitchLabel}</span>
                    {themeSwitcher}
                  </div>
                  <div className="appearance-row">
                    <span className="appearance-label">{t.accentLabel}</span>
                    <div className="accent-dots" role="group" aria-label={t.accentLabel}>
                      {(["teal", "indigo", "emerald", "amber"] as const).map((preset) => (
                        <button
                          key={preset}
                          type="button"
                          className={`accent-dot is-${preset} ${accent === preset ? "is-active" : ""}`}
                          aria-label={`${t.accentLabel}: ${preset}`}
                          aria-pressed={accent === preset}
                          onClick={() => {
                            setAccent(preset);
                            saveUiPref("tgagent.ui.accent", preset);
                          }}
                        />
                      ))}
                    </div>
                  </div>
                  <div className="appearance-row">
                    <span className="appearance-label">{t.densityLabel}</span>
                    <button
                      type="button"
                      className="btn btn-sm"
                      aria-label={t.densityLabel}
                      onClick={() =>
                        setDensity((d) => {
                          const next = d === "comfortable" ? "compact" : "comfortable";
                          saveUiPref("tgagent.ui.density", next);
                          return next;
                        })
                      }
                    >
                      {density === "compact" ? t.densityCompact : t.densityComfortable}
                    </button>
                  </div>
                </div>
              ) : null}
            </div>
            <button
              type="button"
              className="btn"
              disabled={loading}
              onClick={() => void refresh(auth, locale)}
            >
              <RefreshCw size={14} aria-hidden="true" />
              {t.refresh}
            </button>
            <button
              type="button"
              className="btn btn-danger"
              onClick={() => setConfirmStop(true)}
            >
              <OctagonAlert size={14} aria-hidden="true" />
              {t.emergencyStop}
            </button>
            <button
              type="button"
              className="btn"
              onClick={() => {
                setAuth(null);
                setSnapshot(null);
                setErrorText(null);
              }}
            >
              <LogOut size={14} aria-hidden="true" />
              {t.signOut}
            </button>
          </div>
        </header>

        <div className="sr-only" role="status" aria-live="polite">
          {liveAnnouncement}
        </div>

        <main id="main-content" className="main-content">
            {!isOnline ? (
              <div className="alert alert-warn" role="alert">
                {t.connectionOfflineLabel}
              </div>
            ) : null}

            {errorText ? (
              <div className="alert alert-danger" role="alert">
                {errorText}
              </div>
            ) : null}

            {confirmStop ? (
              <div className="alert alert-danger" role="dialog" aria-label={t.emergencyStop}>
                <p style={{ marginTop: 0 }}>{t.confirmStopPrompt}</p>
                <div className="row-actions">
                  <button
                    type="button"
                    className="btn btn-danger"
                    disabled={busyKey === "stop"}
                    onClick={() => {
                      setConfirmStop(false);
                      void runMutation("stop", () => client.emergencyStop(auth, locale));
                    }}
                  >
                    {t.confirmStopButton}
                  </button>
                  <button
                    type="button"
                    className="btn"
                    onClick={() => setConfirmStop(false)}
                  >
                    {t.cancelButton}
                  </button>
                </div>
              </div>
            ) : null}

            {loading && !snapshot ? <p className="muted">{t.loading}</p> : null}

            {snapshot && section === "chat" ? (
              <ChatWorkspace
                client={client}
                auth={auth}
                locale={locale}
                t={t}
                activeAccount={activeAccount}
                conversations={snapshot.conversations}
                approvals={snapshot.approvals}
                busyKey={busyKey}
                onApprove={(id) =>
                  void runMutation(`approve:${id}`, () =>
                    client.resolveApproval(auth, locale, id, "approve")
                  )
                }
                onDeny={(id) =>
                  void runMutation(`deny:${id}`, () =>
                    client.resolveApproval(auth, locale, id, "deny")
                  )
                }
                onRefresh={() => refresh(auth, locale)}
              />
            ) : snapshot && section === "operations" ? (
              <OperationsPanels
                t={t}
                jobs={snapshot.jobs}
                accounts={snapshot.accounts}
                plugins={snapshot.plugins}
                settings={snapshot.settings}
                activeAccount={activeAccount}
                busyKey={busyKey}
                onSelectAccount={setActiveAccount}
                onPauseAccount={(id) =>
                  void runMutation(`acct:pause:${id}`, () =>
                    client.pauseAccount(auth, locale, id)
                  )
                }
                onResumeAccount={(id) =>
                  void runMutation(`acct:resume:${id}`, () =>
                    client.resumeAccount(auth, locale, id)
                  )
                }
                onCreateJob={(payload) =>
                  void runMutation("job:create", () => client.createJob(auth, locale, payload))
                }
                onToggleJob={(id, enabled) =>
                  void runMutation(`job:toggle:${id}`, () =>
                    client.toggleJob(auth, locale, id, enabled)
                  )
                }
                onDeleteJob={(id) =>
                  void runMutation(`job:delete:${id}`, () => client.deleteJob(auth, locale, id))
                }
                onTogglePlugin={(name, enabled) =>
                  void runMutation(`plugin:${name}`, () =>
                    client.togglePlugin(auth, locale, name, enabled)
                  )
                }
                onSaveSettings={(payload) =>
                  void runMutation("settings:save", () =>
                    client.updateSettings(auth, locale, payload)
                  )
                }
              />
            ) : snapshot ? (
              <DashboardPanels
                section={section}
                snapshot={snapshot}
                t={t}
                busyKey={busyKey}
                onApprove={(id) =>
                  void runMutation(`apr:${id}`, () =>
                    client.resolveApproval(auth, locale, id, "approve")
                  )
                }
                onDeny={(id) =>
                  void runMutation(`apr:${id}`, () =>
                    client.resolveApproval(auth, locale, id, "deny")
                  )
                }
                onRevokeConsent={(id) =>
                  void runMutation(`consent:${id}`, () =>
                    client.revokeConsent(auth, locale, id)
                  )
                }
                onReconcileNotification={(id) =>
                  void runMutation(`notif:${id}`, () =>
                    client.reconcileNotification(auth, locale, id, true)
                  )
                }
                onCreateSubscription={(payload) =>
                  void runMutation("sub:create", () =>
                    client.createSubscription(auth, locale, payload)
                  )
                }
                onToggleSubscription={(id, paused) =>
                  void runMutation(`sub:toggle:${id}`, () =>
                    client.toggleSubscription(auth, locale, id, paused)
                  )
                }
                onCreateProfile={(payload) =>
                  void runMutation("profile:create", () =>
                    client.createProfile(auth, locale, payload)
                  )
                }
                onUpdatePolicy={(methodName, decision) =>
                  void runMutation(`policy:${methodName}`, () =>
                    client.updatePolicy(auth, locale, methodName, decision)
                  )
                }
                onDeleteMemory={(key, scopeKey) =>
                  void runMutation(`memory:del:${key}`, () =>
                    client.deleteMemoryFact(auth, locale, key, scopeKey)
                  )
                }
                onResetMemorySummary={(scopeKey) =>
                  void runMutation("memory:reset-summary", () =>
                    client.resetMemorySummary(auth, locale, scopeKey)
                  )
                }
                onAddPersonaExample={(personaId, payload) =>
                  void runMutation("persona:example", () =>
                    client.addPersonaExample(auth, locale, personaId, payload)
                  )
                }
                onDeletePersonaExample={(exampleId) =>
                  void runMutation(`persona:ex:${exampleId}`, () =>
                    client.deletePersonaExample(auth, locale, exampleId)
                  )
                }
              />
            ) : null}
          </main>
      </div>
    </div>
  );
}

export default App;
