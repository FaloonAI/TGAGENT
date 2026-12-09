import { Bot, Shield } from "lucide-react";
import { useState, type FormEvent } from "react";
import type { Messages } from "../i18n/messages";
import type { AccountItem, AdminLocale, JobItem, SettingsSnapshot } from "../types/api";

interface OperationsPanelsProps {
  t: Messages;
  jobs: JobItem[];
  accounts: AccountItem[];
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
  onSaveSettings: (payload: Record<string, unknown>) => void;
}

export function OperationsPanels({
  t,
  jobs,
  accounts,
  settings,
  activeAccount,
  busyKey,
  onSelectAccount,
  onPauseAccount,
  onResumeAccount,
  onCreateJob,
  onToggleJob,
  onDeleteJob,
  onSaveSettings,
}: OperationsPanelsProps) {
  const [jobName, setJobName] = useState("");
  const [jobPrompt, setJobPrompt] = useState("");
  const [jobSchedule, setJobSchedule] = useState("*/30 * * * *");
  const [settingsLocale, setSettingsLocale] = useState<AdminLocale>(
    settings?.admin?.locale ?? "ru"
  );
  const [settingsModel, setSettingsModel] = useState<string>(settings?.llm?.model ?? "");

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
    const payload: Record<string, unknown> = {
      admin: { locale: settingsLocale },
    };
    if (settingsModel.trim()) {
      payload.llm = { model: settingsModel.trim() };
    }
    onSaveSettings(payload);
  };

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

      <section className="panel" aria-labelledby="settings-heading">
        <div className="panel-header">
          <h2 id="settings-heading" className="panel-title">
            {t.settingsTitle}
          </h2>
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
            <label htmlFor="settings-model-input">{t.settingsModelLabel}</label>
            <input
              id="settings-model-input"
              className="input"
              value={settingsModel}
              onChange={(e) => setSettingsModel(e.target.value)}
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
