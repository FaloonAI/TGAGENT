import { Bot, Puzzle, Shield, Sliders } from "lucide-react";
import { useState, type FormEvent } from "react";
import type { Messages } from "../i18n/messages";
import type { AccountItem, AdminLocale, JobItem, PluginItem, SettingsSnapshot } from "../types/api";

interface OperationsPanelsProps {
  t: Messages;
  jobs: JobItem[];
  accounts: AccountItem[];
  plugins: PluginItem[];
  settings: SettingsSnapshot | null;
  activeAccount: string;
  busyKey: string | null;
  onSelectAccount: (accountId: string) => void;
  onPauseAccount: (accountId: string) => void;
  onResumeAccount: (accountId: string) => void;
  onCreateJob: (payload: {
    name: string;
    prompt: string;
    schedule_kind: string;
    schedule_expr: string;
  }) => void;
  onToggleJob: (jobId: string, enabled: boolean) => void;
  onDeleteJob: (jobId: string) => void;
  onTogglePlugin: (name: string, enabled: boolean) => void;
  onSaveSettings: (payload: Record<string, unknown>) => void;
}

export function OperationsPanels({
  t,
  jobs,
  accounts,
  plugins,
  settings,
  activeAccount,
  busyKey,
  onSelectAccount,
  onPauseAccount,
  onResumeAccount,
  onCreateJob,
  onToggleJob,
  onDeleteJob,
  onTogglePlugin,
  onSaveSettings,
}: OperationsPanelsProps) {
  const [jobName, setJobName] = useState("");
  const [jobPrompt, setJobPrompt] = useState("");
  const [jobSchedule, setJobSchedule] = useState("*/30 * * * *");
  const [settingsLocale, setSettingsLocale] = useState<AdminLocale>(
    settings?.locale ?? settings?.admin?.locale ?? "ru"
  );
  const [settingsProvider, setSettingsProvider] = useState<string>(
    settings?.llm?.provider ?? "openai"
  );
  const [settingsModel, setSettingsModel] = useState<string>(settings?.llm?.model ?? "");
  const [settingsBaseUrl, setSettingsBaseUrl] = useState<string>(settings?.llm?.base_url ?? "");
  const [settingsApiKey, setSettingsApiKey] = useState<string>("");

  const handleJobSubmit = (event: FormEvent) => {
    event.preventDefault();
    if (!jobName.trim() || !jobPrompt.trim() || !jobSchedule.trim()) return;
    onCreateJob({
      name: jobName.trim(),
      prompt: jobPrompt.trim(),
      schedule_kind: "cron",
      schedule_expr: jobSchedule.trim(),
    });
    setJobName("");
    setJobPrompt("");
  };

  const handleSettingsSubmit = (event: FormEvent) => {
    event.preventDefault();
    const llmPayload: Record<string, string> = {};
    if (settingsProvider.trim()) llmPayload.provider = settingsProvider.trim();
    if (settingsModel.trim()) llmPayload.model = settingsModel.trim();
    if (settingsBaseUrl.trim()) llmPayload.base_url = settingsBaseUrl.trim();
    if (settingsApiKey.trim()) llmPayload.api_key = settingsApiKey.trim();

    const payload: Record<string, unknown> = {
      locale: settingsLocale,
    };
    if (Object.keys(llmPayload).length > 0) {
      payload.llm = llmPayload;
    }
    onSaveSettings(payload);
    setSettingsApiKey("");
  };

  const providers = settings?.llm?.available_providers ?? [
    "openai",
    "anthropic",
    "openai-compatible",
    "ollama",
  ];

  return (
    <>
      <section className="panel" aria-labelledby="accounts-heading">
        <div className="panel-header">
          <div className="panel-title-wrap">
            <span className="nav-icon-badge" aria-hidden="true">
              <Bot size={15} />
            </span>
            <h2 id="accounts-heading" className="panel-title">
              {t.accountsTitle}
            </h2>
          </div>
          <Shield size={15} className="muted" aria-hidden="true" />
        </div>
        {accounts.length === 0 ? (
          <p className="muted">{t.emptyItems}</p>
        ) : (
          <div className="list-stack">
            {accounts.map((acct) => (
              <div key={acct.account_id} className="list-row">
                <div className="row-main">
                  <strong className="mono">{acct.account_id}</strong>
                  <div className="muted">
                    {acct.state} {acct.detail ? `· ${acct.detail}` : ""}
                  </div>
                </div>
                <div className="row-actions">
                  <button
                    type="button"
                    className={`btn ${activeAccount === acct.account_id ? "btn-primary" : ""}`}
                    onClick={() => onSelectAccount(acct.account_id)}
                  >
                    {acct.account_id}
                  </button>
                  {acct.paused ? (
                    <button
                      type="button"
                      className="btn"
                      disabled={busyKey === `acct:resume:${acct.account_id}`}
                      onClick={() => onResumeAccount(acct.account_id)}
                    >
                      {t.accountResumeAction}
                    </button>
                  ) : (
                    <button
                      type="button"
                      className="btn btn-danger"
                      disabled={busyKey === `acct:pause:${acct.account_id}`}
                      onClick={() => onPauseAccount(acct.account_id)}
                    >
                      {t.accountPauseAction}
                    </button>
                  )}
                </div>
              </div>
            ))}
          </div>
        )}
      </section>

      <section className="panel" aria-labelledby="jobs-heading">
        <div className="panel-header">
          <h2 id="jobs-heading" className="panel-title">
            {t.jobsTitle}
          </h2>
        </div>
        <form onSubmit={handleJobSubmit} className="list-stack">
          <div className="field">
            <label htmlFor="job-name-input">{t.jobNameLabel}</label>
            <input
              id="job-name-input"
              className="input"
              value={jobName}
              onChange={(e) => setJobName(e.target.value)}
              required
            />
          </div>
          <div className="field">
            <label htmlFor="job-prompt-input">{t.jobPromptLabel}</label>
            <input
              id="job-prompt-input"
              className="input"
              value={jobPrompt}
              onChange={(e) => setJobPrompt(e.target.value)}
              required
            />
          </div>
          <div className="field">
            <label htmlFor="job-schedule-input">{t.jobScheduleLabel}</label>
            <input
              id="job-schedule-input"
              className="input"
              value={jobSchedule}
              onChange={(e) => setJobSchedule(e.target.value)}
              required
            />
          </div>
          <div>
            <button type="submit" className="btn btn-primary" disabled={busyKey === "job:create"}>
              {t.jobCreateAction}
            </button>
          </div>
        </form>

        {jobs.length === 0 ? (
          <p className="muted">{t.emptyItems}</p>
        ) : (
          <div className="list-stack">
            {jobs.map((job) => (
              <div key={job.id} className="list-row">
                <div className="row-main">
                  <strong className="mono">{job.name}</strong>
                  <div className="muted">
                    {job.schedule_kind}: {job.schedule_expr} · {job.status}
                  </div>
                </div>
                <div className="row-actions">
                  <button
                    type="button"
                    className="btn"
                    disabled={busyKey === `job:toggle:${job.id}`}
                    onClick={() => onToggleJob(job.id, !job.enabled)}
                  >
                    {job.enabled ? t.jobDisableAction : t.jobEnableAction}
                  </button>
                  <button
                    type="button"
                    className="btn btn-danger"
                    disabled={busyKey === `job:delete:${job.id}`}
                    onClick={() => onDeleteJob(job.id)}
                  >
                    {t.jobDeleteAction}
                  </button>
                </div>
              </div>
            ))}
          </div>
        )}
      </section>

      <section className="panel" aria-labelledby="plugins-heading">
        <div className="panel-header">
          <div className="panel-title-wrap">
            <span className="nav-icon-badge" aria-hidden="true">
              <Puzzle size={15} />
            </span>
            <h2 id="plugins-heading" className="panel-title">
              {t.pluginsTitle}
            </h2>
          </div>
        </div>
        {plugins.length === 0 ? (
          <p className="muted">{t.emptyItems}</p>
        ) : (
          <div className="plugin-grid">
            {plugins.map((plugin) => (
              <div key={plugin.name} className="plugin-card">
                <div>
                  <div className="panel-header" style={{ marginBottom: "8px" }}>
                    <strong className="mono">{plugin.name}</strong>
                    <span className={`badge ${plugin.ok ? "badge-live" : "badge-warn"}`}>
                      {plugin.enabled ? t.pluginEnabled : t.pluginDisabled}
                    </span>
                  </div>
                  <p className="muted">{plugin.description}</p>
                  {plugin.tools.length > 0 ? (
                    <div className="muted mono" style={{ marginTop: "6px" }}>
                      {t.pluginTools}: {plugin.tools.map((tool) => tool.name).join(", ")}
                    </div>
                  ) : null}
                  {plugin.missing_requirements.length > 0 ? (
                    <div className="alert alert-danger" style={{ marginTop: "8px" }}>
                      {t.pluginMissingReqs}: {plugin.missing_requirements.join(", ")}
                    </div>
                  ) : null}
                </div>
                <div className="row-actions">
                  <button
                    type="button"
                    className={`btn ${plugin.enabled ? "" : "btn-primary"}`}
                    disabled={busyKey === `plugin:${plugin.name}`}
                    onClick={() => onTogglePlugin(plugin.name, !plugin.enabled)}
                  >
                    {plugin.enabled ? t.pluginDisableAction : t.pluginEnableAction}
                  </button>
                </div>
              </div>
            ))}
          </div>
        )}
      </section>

      <section className="panel" aria-labelledby="settings-heading">
        <div className="panel-header">
          <div className="panel-title-wrap">
            <span className="nav-icon-badge" aria-hidden="true">
              <Sliders size={15} />
            </span>
            <h2 id="settings-heading" className="panel-title">
              {t.settingsTitle}
            </h2>
          </div>
          <span className={`badge ${settings?.llm?.api_key_set ? "badge-live" : "badge-warn"}`}>
            {settings?.llm?.api_key_set ? t.llmApiKeySet : t.llmApiKeyNotSet}
          </span>
        </div>
        <p className="muted">{t.settingsSecretMaskedNotice}</p>
        <form onSubmit={handleSettingsSubmit} className="list-stack">
          <div className="field">
            <label htmlFor="settings-locale-select">{t.settingsLocaleLabel}</label>
            <select
              id="settings-locale-select"
              className="select"
              value={settingsLocale}
              onChange={(e) => setSettingsLocale(e.target.value === "en" ? "en" : "ru")}
            >
              <option value="ru">RU</option>
              <option value="en">EN</option>
            </select>
          </div>
          <div className="field">
            <label htmlFor="settings-provider-select">{t.llmProviderLabel}</label>
            <select
              id="settings-provider-select"
              className="select"
              value={settingsProvider}
              onChange={(e) => setSettingsProvider(e.target.value)}
            >
              {providers.map((p) => (
                <option key={p} value={p}>
                  {p}
                </option>
              ))}
            </select>
          </div>
          <div className="field">
            <label htmlFor="settings-model-input">{t.settingsModelLabel}</label>
            <input
              id="settings-model-input"
              className="input"
              value={settingsModel}
              onChange={(e) => setSettingsModel(e.target.value)}
            />
          </div>
          <div className="field">
            <label htmlFor="settings-baseurl-input">{t.llmBaseUrlLabel}</label>
            <input
              id="settings-baseurl-input"
              className="input"
              value={settingsBaseUrl}
              onChange={(e) => setSettingsBaseUrl(e.target.value)}
              placeholder="https://api.openai.com/v1"
            />
          </div>
          <div className="field">
            <label htmlFor="settings-apikey-input">{t.llmApiKeyLabel}</label>
            <input
              id="settings-apikey-input"
              type="password"
              className="input"
              autoComplete="off"
              value={settingsApiKey}
              onChange={(e) => setSettingsApiKey(e.target.value)}
              placeholder="sk-..."
            />
          </div>
          <div>
            <button
              type="submit"
              className="btn btn-primary"
              disabled={busyKey === "settings:save"}
            >
              {t.settingsSaveAction}
            </button>
          </div>
        </form>
      </section>
    </>
  );
}
