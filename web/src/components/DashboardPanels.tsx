import { Activity, Clock, Coins, MessageCircle, Server, ShieldCheck, UserCheck } from "lucide-react";
import { useState, type FormEvent } from "react";
import type { Messages } from "../i18n/messages";
import type { AdminLocale, DashboardSnapshot, NavSection } from "../types/api";

interface DashboardPanelsProps {
  section: NavSection;
  snapshot: DashboardSnapshot;
  t: Messages;
  busyKey: string | null;
  onApprove: (approvalId: string) => void;
  onDeny: (approvalId: string) => void;
  onRevokeConsent: (consentId: string) => void;
  onReconcileNotification: (notificationId: string) => void;
  onCreateSubscription?: (payload: { chat_id: number; event_type: string }) => void;
  onToggleSubscription?: (subId: string, paused: boolean) => void;
  onCreateProfile?: (payload: {
    persona_id: string;
    name: string;
    locale: AdminLocale;
    role_description?: string;
    style_rules?: string;
    tone?: string;
  }) => void;
  onUpdatePolicy?: (method: string, decision: "allow" | "confirm" | "deny" | "reset") => void;
  onDeleteMemory?: (key: string, scopeKey: string) => void;
  onResetMemorySummary?: (scopeKey: string) => void;
  onAddPersonaExample?: (
    personaId: string,
    payload: { user_input: string; assistant_reply: string }
  ) => void;
  onDeletePersonaExample?: (exampleId: string) => void;
}

export function DashboardPanels({
  section,
  snapshot,
  t,
  busyKey,
  onApprove,
  onDeny,
  onRevokeConsent,
  onReconcileNotification,
  onCreateSubscription,
  onToggleSubscription,
  onCreateProfile,
  onUpdatePolicy,
  onDeleteMemory,
  onResetMemorySummary,
  onAddPersonaExample,
  onDeletePersonaExample,
}: DashboardPanelsProps) {
  const [subChatId, setSubChatId] = useState("");
  const [subEventType, setSubEventType] = useState("new_message");
  const [profileId, setProfileId] = useState("");
  const [profileName, setProfileName] = useState("");
  const [profileRole, setProfileRole] = useState("");
  const [profileStyle, setProfileStyle] = useState("");
  const [profileTone, setProfileTone] = useState("");
  const [exPersonaId, setExPersonaId] = useState("default");
  const [exUserInput, setExUserInput] = useState("");
  const [exAssistantReply, setExAssistantReply] = useState("");
  const [auditFilter, setAuditFilter] = useState("");
  const [onlyErrors, setOnlyErrors] = useState(false);

  const handleCreateSub = (event: FormEvent) => {
    event.preventDefault();
    const parsedChat = Number(subChatId.trim());
    if (!Number.isFinite(parsedChat) || !subEventType.trim() || !onCreateSubscription) return;
    onCreateSubscription({ chat_id: parsedChat, event_type: subEventType.trim() });
    setSubChatId("");
  };

  const handleCreateProfile = (event: FormEvent) => {
    event.preventDefault();
    if (!profileId.trim() || !profileName.trim() || !onCreateProfile) return;
    onCreateProfile({
      persona_id: profileId.trim(),
      name: profileName.trim(),
      locale: "ru",
      role_description: profileRole.trim(),
      style_rules: profileStyle.trim(),
      tone: profileTone.trim(),
    });
    setProfileId("");
    setProfileName("");
    setProfileRole("");
    setProfileStyle("");
    setProfileTone("");
  };

  const handleAddExample = (event: FormEvent) => {
    event.preventDefault();
    if (!exUserInput.trim() || !exAssistantReply.trim() || !onAddPersonaExample) return;
    onAddPersonaExample(exPersonaId.trim() || "default", {
      user_input: exUserInput.trim(),
      assistant_reply: exAssistantReply.trim(),
    });
    setExUserInput("");
    setExAssistantReply("");
  };
  const pendingApprovals = snapshot.approvals.filter((a) => a.status === "pending").length;
  const activeConsents = snapshot.consents.filter((c) => c.active).length;
  const tokensUsed = snapshot.budgets.totals?.tokens_used ?? 0;
  const tokensLimit = snapshot.budgets.totals?.tokens_limit ?? 0;
  const pct = tokensLimit > 0 ? Math.min(100, Math.round((tokensUsed / tokensLimit) * 100)) : 0;

  const roleLabel =
    snapshot.status.actor.role === "owner"
      ? t.roleOwner
      : snapshot.status.actor.role === "operator"
        ? t.roleOperator
        : snapshot.status.actor.role === "viewer"
          ? t.roleViewer
          : snapshot.status.actor.role;

  if (section === "overview") {
    const components = snapshot.status.status?.components ?? [];
    return (
      <>
        <div className="metrics-grid">
          <div className="metric-card">
            <div className="metric-header">
              <div className="metric-label">{t.approvalsTitle}</div>
              <span className="nav-icon-badge" aria-hidden="true">
                <ShieldCheck size={14} />
              </span>
            </div>
            <div className="metric-value">{pendingApprovals}</div>
          </div>
          <div className="metric-card">
            <div className="metric-header">
              <div className="metric-label">{t.consentsTitle}</div>
              <span className="nav-icon-badge" aria-hidden="true">
                <UserCheck size={14} />
              </span>
            </div>
            <div className="metric-value">{activeConsents}</div>
          </div>
          <div className="metric-card">
            <div className="metric-header">
              <div className="metric-label">{t.budgetsTokens}</div>
              <span className="nav-icon-badge" aria-hidden="true">
                <Coins size={14} />
              </span>
            </div>
            <div className="metric-value">
              {tokensUsed} / {tokensLimit}
            </div>
          </div>
          <div className="metric-card">
            <div className="metric-header">
              <div className="metric-label">{t.actorRole}</div>
              <span className="nav-icon-badge" aria-hidden="true">
                <Activity size={14} />
              </span>
            </div>
            <div className="metric-value">{roleLabel}</div>
          </div>
        </div>

        <section className="panel" aria-labelledby="health-heading">
          <div className="panel-header">
            <div className="panel-title-wrap">
              <span className="nav-icon-badge" aria-hidden="true">
                <Activity size={15} />
              </span>
              <h2 id="health-heading" className="panel-title">
                {t.healthComponentsTitle}
              </h2>
            </div>
          </div>
          {components.length === 0 ? (
            <p className="muted">{snapshot.status.message}</p>
          ) : (
            <div className="subsystems-grid">
              {components.map((comp) => {
                const isLive = comp.status === "ok";
                const compTitle =
                  comp.name === "telegram"
                    ? t.subsystemTelegram
                    : comp.name === "scheduler"
                      ? t.subsystemScheduler
                      : comp.name;
                const CompIcon =
                  comp.name === "telegram"
                    ? MessageCircle
                    : comp.name === "scheduler"
                      ? Clock
                      : Server;
                return (
                  <div key={comp.name} className="subsystem-card">
                    <div className="subsystem-left">
                      <span className="subsystem-icon" aria-hidden="true">
                        <CompIcon size={17} />
                      </span>
                      <div className="row-main">
                        <strong>{compTitle}</strong>
                        <div className="muted mono">
                          <span>{comp.name}</span>
                          {comp.detail ? <span> · {comp.detail}</span> : null}
                        </div>
                      </div>
                    </div>
                    <span
                      className={`badge ${
                        isLive
                          ? "badge-live"
                          : comp.status === "degraded"
                            ? "badge-warn"
                            : "badge-danger"
                      }`}
                    >
                      <span
                        className={`status-dot ${isLive ? "is-live" : "is-offline"}`}
                        aria-hidden="true"
                      />
                      {isLive ? t.subsystemLive : t.subsystemOffline}
                    </span>
                  </div>
                );
              })}
            </div>
          )}
        </section>
      </>
    );
  }

  if (section === "governance") {
    return (
      <>
        <section className="panel" aria-labelledby="approvals-heading">
          <div className="panel-header">
            <h2 id="approvals-heading" className="panel-title">
              {t.approvalsTitle}
            </h2>
          </div>
          {snapshot.approvals.length === 0 ? (
            <p className="muted">{t.emptyItems}</p>
          ) : (
            <div className="list-stack">
              {snapshot.approvals.map((apr) => (
                <div key={apr.approval_id} className="list-row">
                  <div className="row-main">
                    <div className="mono">{apr.method}</div>
                    <div>{apr.summary}</div>
                    <div className="muted mono">
                      {apr.approval_id}
                      {apr.target ? ` • ${apr.target}` : ""}
                    </div>
                  </div>
                  <div className="row-actions">
                    <span
                      className={`badge ${
                        apr.status === "approved"
                          ? "badge-live"
                          : apr.status === "denied"
                            ? "badge-danger"
                            : "badge-warn"
                      }`}
                    >
                      {apr.status === "pending"
                        ? t.statusPending
                        : apr.status === "approved"
                          ? t.statusApproved
                          : t.statusDenied}
                    </span>
                    {apr.status === "pending" ? (
                      <>
                        <button
                          type="button"
                          className="btn btn-primary"
                          disabled={busyKey === `apr:${apr.approval_id}`}
                          aria-label={`${t.approveAction} ${apr.approval_id}`}
                          onClick={() => onApprove(apr.approval_id)}
                        >
                          {t.approveAction}
                        </button>
                        <button
                          type="button"
                          className="btn btn-danger"
                          disabled={busyKey === `apr:${apr.approval_id}`}
                          aria-label={`${t.denyAction} ${apr.approval_id}`}
                          onClick={() => onDeny(apr.approval_id)}
                        >
                          {t.denyAction}
                        </button>
                      </>
                    ) : null}
                  </div>
                </div>
              ))}
            </div>
          )}
        </section>

        <section className="panel" aria-labelledby="policy-heading">
          <div className="panel-header">
            <h2 id="policy-heading" className="panel-title">
              {t.policyTitle}
            </h2>
            {snapshot.policy?.read_only_mode ? (
              <span className="badge badge-warn">{t.policyReadOnly}</span>
            ) : null}
          </div>
          {!snapshot.policy || snapshot.policy.methods.length === 0 ? (
            <p className="muted">{t.emptyItems}</p>
          ) : (
            <div style={{ overflowX: "auto" }}>
              <table className="policy-table">
                <thead>
                  <tr>
                    <th>Method</th>
                    <th>Risk</th>
                    <th>Decision</th>
                    <th>Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {snapshot.policy.methods.map((rule) => (
                    <tr key={rule.method}>
                      <td className="mono">
                        {rule.method}{" "}
                        {rule.from_chat_override ? (
                          <span className="badge badge-warn">{t.policyChatOverride}</span>
                        ) : null}
                      </td>
                      <td className="mono muted">{rule.risk}</td>
                      <td>
                        <span
                          className={`badge ${
                            rule.decision === "allow"
                              ? "badge-live"
                              : rule.decision === "deny"
                                ? "badge-danger"
                                : "badge-warn"
                          }`}
                        >
                          {rule.decision}
                        </span>
                      </td>
                      <td>
                        {onUpdatePolicy ? (
                          <div className="row-actions">
                            {(["allow", "confirm", "deny", "reset"] as const).map((dec) => (
                              <button
                                key={dec}
                                type="button"
                                className="btn btn-sm"
                                disabled={busyKey === `policy:${rule.method}`}
                                onClick={() => onUpdatePolicy(rule.method, dec)}
                              >
                                {dec === "allow"
                                  ? t.policyAllow
                                  : dec === "confirm"
                                    ? t.policyConfirm
                                    : dec === "deny"
                                      ? t.policyDeny
                                      : t.policyReset}
                              </button>
                            ))}
                          </div>
                        ) : null}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>

        <section className="panel" aria-labelledby="consents-heading">
          <div className="panel-header">
            <h2 id="consents-heading" className="panel-title">
              {t.consentsTitle}
            </h2>
          </div>
          {snapshot.consents.length === 0 ? (
            <p className="muted">{t.emptyItems}</p>
          ) : (
            <div className="list-stack">
              {snapshot.consents.map((rec) => (
                <div key={rec.consent_id} className="list-row">
                  <div className="row-main">
                    <strong>{rec.subject}</strong>
                    <div className="muted mono">
                      {rec.consent_id} • {rec.purposes.join(", ")}
                    </div>
                  </div>
                  <div className="row-actions">
                    <span className={`badge ${rec.active ? "badge-live" : "badge-danger"}`}>
                      {rec.active ? t.consentActive : t.consentRevoked}
                    </span>
                    {rec.active ? (
                      <button
                        type="button"
                        className="btn btn-danger"
                        disabled={busyKey === `consent:${rec.consent_id}`}
                        aria-label={`${t.revokeAction} ${rec.consent_id}`}
                        onClick={() => onRevokeConsent(rec.consent_id)}
                      >
                        {t.revokeAction}
                      </button>
                    ) : null}
                  </div>
                </div>
              ))}
            </div>
          )}
        </section>
      </>
    );
  }

  if (section === "profiles") {
    return (
      <>
        <section className="panel" aria-labelledby="budgets-heading">
          <div className="panel-header">
            <h2 id="budgets-heading" className="panel-title">
              {t.budgetsTitle}
            </h2>
          </div>
          <div className="budget-kpi-grid">
            <div className="budget-kpi-item">
              <span className="appearance-label">{t.budgetsProvider}</span>
              <strong className="mono">{snapshot.budgets.provider || "—"}</strong>
            </div>
            <div className="budget-kpi-item">
              <span className="appearance-label">{t.budgetsModel}</span>
              <strong className="mono">{snapshot.budgets.model || "—"}</strong>
            </div>
            <div className="budget-kpi-item">
              <span className="appearance-label">{t.budgetsRequests}</span>
              <strong className="mono">{snapshot.budgets.totals?.requests ?? 0}</strong>
            </div>
            <div className="budget-kpi-item">
              <span className="appearance-label">{t.budgetsTokens}</span>
              <strong className="mono">
                {tokensLimit > 0 ? `${tokensUsed} / ${tokensLimit} (${pct}%)` : `${tokensUsed} · ${t.budgetUnlimited}`}
              </strong>
            </div>
          </div>
          {tokensLimit > 0 ? (
            <div className="progress-track" aria-label={t.budgetsTokens}>
              <div className="progress-fill" style={{ width: `${pct}%` }} />
            </div>
          ) : null}
        </section>

        <section className="panel" aria-labelledby="profiles-heading">
          <div className="panel-header">
            <h2 id="profiles-heading" className="panel-title">
              {t.profilesTitle}
            </h2>
          </div>
          {onCreateProfile ? (
            <form onSubmit={handleCreateProfile} className="list-stack" style={{ marginBottom: 12 }}>
              <div className="form-grid-2">
              <div className="field">
                <label htmlFor="profile-id-input">{t.profileIdLabel}</label>
                <input
                  id="profile-id-input"
                  className="input"
                  value={profileId}
                  onChange={(e) => setProfileId(e.target.value)}
                  required
                />
              </div>
              <div className="field">
                <label htmlFor="profile-name-input">{t.profileNameLabel}</label>
                <input
                  id="profile-name-input"
                  className="input"
                  value={profileName}
                  onChange={(e) => setProfileName(e.target.value)}
                  required
                />
              </div>
              <div className="field">
                <label htmlFor="profile-role-input">{t.personaRolePromptLabel}</label>
                <input
                  id="profile-role-input"
                  className="input"
                  value={profileRole}
                  onChange={(e) => setProfileRole(e.target.value)}
                />
              </div>
              <div className="field">
                <label htmlFor="profile-style-input">{t.personaStyleRulesLabel}</label>
                <input
                  id="profile-style-input"
                  className="input"
                  value={profileStyle}
                  onChange={(e) => setProfileStyle(e.target.value)}
                />
              </div>
              <div className="field">
                <label htmlFor="profile-tone-input">{t.personaToneLabel}</label>
                <input
                  id="profile-tone-input"
                  className="input"
                  value={profileTone}
                  onChange={(e) => setProfileTone(e.target.value)}
                />
              </div>
              </div>
              <div>
                <button
                  type="submit"
                  className="btn btn-primary"
                  disabled={busyKey === "profile:create"}
                >
                  {t.profileCreateAction}
                </button>
              </div>
            </form>
          ) : null}
          {snapshot.profiles.length === 0 ? (
            <p className="muted">{t.emptyItems}</p>
          ) : (
            <div className="list-stack">
              {snapshot.profiles.map((p) => (
                <div key={p.persona_id} className="list-row">
                  <div className="row-main">
                    <strong>{p.name}</strong>
                    <div className="muted mono">
                      {p.persona_id} • {p.locale}
                    </div>
                  </div>
                  <span className="badge badge-live">{p.status}</span>
                </div>
              ))}
            </div>
          )}
        </section>

        <section className="panel" aria-labelledby="persona-examples-heading">
          <div className="panel-header">
            <h2 id="persona-examples-heading" className="panel-title">
              {t.personaExamplesTitle}
            </h2>
          </div>
          {onAddPersonaExample ? (
            <form onSubmit={handleAddExample} className="list-stack" style={{ marginBottom: 12 }}>
              <div className="field">
                <label htmlFor="ex-persona-input">{t.profileIdLabel}</label>
                <input
                  id="ex-persona-input"
                  className="input"
                  value={exPersonaId}
                  onChange={(e) => setExPersonaId(e.target.value)}
                  required
                />
              </div>
              <div className="field">
                <label htmlFor="ex-user-input">{t.personaExampleUserLabel}</label>
                <input
                  id="ex-user-input"
                  className="input"
                  value={exUserInput}
                  onChange={(e) => setExUserInput(e.target.value)}
                  required
                />
              </div>
              <div className="field">
                <label htmlFor="ex-assistant-input">{t.personaExampleAssistantLabel}</label>
                <input
                  id="ex-assistant-input"
                  className="input"
                  value={exAssistantReply}
                  onChange={(e) => setExAssistantReply(e.target.value)}
                  required
                />
              </div>
              <div>
                <button
                  type="submit"
                  className="btn btn-primary"
                  disabled={busyKey === "persona:example"}
                >
                  {t.personaAddExampleAction}
                </button>
              </div>
            </form>
          ) : null}
          {!snapshot.personas || snapshot.personas.examples.length === 0 ? (
            <p className="muted">{t.emptyItems}</p>
          ) : (
            <div className="list-stack">
              {snapshot.personas.examples.map((ex) => (
                <div key={ex.example_id} className="list-row">
                  <div className="row-main">
                    <div className="mono">{ex.persona_id}</div>
                    <div>{ex.user_input}</div>
                    <div className="muted">{ex.assistant_reply}</div>
                  </div>
                  {onDeletePersonaExample ? (
                    <button
                      type="button"
                      className="btn btn-danger btn-sm"
                      disabled={busyKey === `persona:ex:${ex.example_id}`}
                      onClick={() => onDeletePersonaExample(ex.example_id)}
                    >
                      {t.personaDeleteExampleAction}
                    </button>
                  ) : null}
                </div>
              ))}
            </div>
          )}
        </section>
      </>
    );
  }

  if (section === "subscriptions") {
    return (
      <>
        <section className="panel" aria-labelledby="subs-heading">
          <div className="panel-header">
            <h2 id="subs-heading" className="panel-title">
              {t.subscriptionsTitle}
            </h2>
          </div>
          {onCreateSubscription ? (
            <form onSubmit={handleCreateSub} className="list-stack" style={{ marginBottom: 12 }}>
              <div className="field">
                <label htmlFor="sub-chat-input">{t.subscriptionChatIdLabel}</label>
                <input
                  id="sub-chat-input"
                  className="input"
                  value={subChatId}
                  onChange={(e) => setSubChatId(e.target.value)}
                  required
                />
              </div>
              <div className="field">
                <label htmlFor="sub-event-input">{t.subscriptionEventTypeLabel}</label>
                <input
                  id="sub-event-input"
                  className="input"
                  value={subEventType}
                  onChange={(e) => setSubEventType(e.target.value)}
                  required
                />
              </div>
              <div>
                <button
                  type="submit"
                  className="btn btn-primary"
                  disabled={busyKey === "sub:create"}
                >
                  {t.subscriptionCreateAction}
                </button>
              </div>
            </form>
          ) : null}
          {snapshot.subscriptions.length === 0 ? (
            <p className="muted">{t.emptyItems}</p>
          ) : (
            <div className="list-stack">
              {snapshot.subscriptions.map((sub) => (
                <div key={sub.id} className="list-row">
                  <div className="row-main">
                    <div className="mono">{sub.id}</div>
                    <div className="muted mono">
                      {sub.scope_key} • chat:{sub.chat_id} • {sub.event_type}
                    </div>
                  </div>
                  <div className="row-actions">
                    <span
                      className={`badge ${sub.enabled && !sub.paused ? "badge-live" : "badge-warn"}`}
                    >
                      {sub.enabled && !sub.paused
                        ? t.subscriptionEnabled
                        : t.subscriptionPaused}
                    </span>
                    {onToggleSubscription ? (
                      <button
                        type="button"
                        className="btn"
                        disabled={busyKey === `sub:toggle:${sub.id}`}
                        onClick={() => onToggleSubscription(sub.id, !sub.paused)}
                      >
                        {sub.paused ? t.subscriptionResumeAction : t.subscriptionPauseAction}
                      </button>
                    ) : null}
                  </div>
                </div>
              ))}
            </div>
          )}
        </section>

        <section className="panel" aria-labelledby="notif-heading">
          <div className="panel-header">
            <h2 id="notif-heading" className="panel-title">
              {t.notificationsTitle}
            </h2>
          </div>
          {snapshot.notifications.length === 0 ? (
            <p className="muted">{t.emptyItems}</p>
          ) : (
            <div className="list-stack">
              {snapshot.notifications.map((n) => (
                <div key={n.id} className="list-row">
                  <div className="row-main">
                    <strong>{n.title}</strong>
                    <div>{n.summary}</div>
                    <div className="muted mono">
                      {n.id} • {n.scope_key}
                    </div>
                  </div>
                  <div className="row-actions">
                    <span className={`badge ${n.state === "sent" ? "badge-live" : "badge-warn"}`}>
                      {n.state}
                    </span>
                    {n.state === "unknown_effect" ? (
                      <button
                        type="button"
                        className="btn"
                        disabled={busyKey === `notif:${n.id}`}
                        onClick={() => onReconcileNotification(n.id)}
                      >
                        {t.reconcileSent}
                      </button>
                    ) : null}
                  </div>
                </div>
              ))}
            </div>
          )}
        </section>
      </>
    );
  }

  return (
    <>
      <section className="panel" aria-labelledby="memory-heading">
        <div className="panel-header">
          <h2 id="memory-heading" className="panel-title">
            {t.memoryTitle}
          </h2>
          {onResetMemorySummary ? (
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              disabled={busyKey === "memory:reset-summary"}
              onClick={() => onResetMemorySummary("")}
            >
              {t.memoryResetSummaryAction}
            </button>
          ) : null}
        </div>
        {snapshot.memory.length === 0 ? (
          <p className="muted">{t.emptyItems}</p>
        ) : (
          <div className="list-stack">
            {snapshot.memory.map((m) => (
              <div key={`${m.scope_key}:${m.key}`} className="list-row">
                <div className="row-main">
                  <div className="mono">{m.key}</div>
                  <div>{m.value}</div>
                  <div className="muted mono">
                    {m.category} • {m.scope_key}
                  </div>
                </div>
                <div className="row-actions">
                  {m.quarantined ? (
                    <span className="badge badge-warn">{t.memoryQuarantined}</span>
                  ) : null}
                  {onDeleteMemory ? (
                    <button
                      type="button"
                      className="btn btn-danger btn-sm"
                      disabled={busyKey === `memory:del:${m.key}`}
                      onClick={() => onDeleteMemory(m.key, m.scope_key)}
                    >
                      {t.memoryDeleteAction}
                    </button>
                  ) : null}
                </div>
              </div>
            ))}
          </div>
        )}
      </section>

      <section className="panel" aria-labelledby="audit-heading">
        <div className="panel-header">
          <h2 id="audit-heading" className="panel-title">
            {t.logsTitle}
          </h2>
          <div className="controls">
            <button
              type="button"
              className={`btn btn-sm ${onlyErrors ? "btn-primary" : ""}`}
              onClick={() => setOnlyErrors((v) => !v)}
            >
              {onlyErrors ? t.logsOnlyErrors : t.logsAllEvents}
            </button>
            <input
              aria-label={t.auditFilterPlaceholder}
              className="input"
              style={{ maxWidth: 220 }}
              placeholder={t.auditFilterPlaceholder}
              value={auditFilter}
              onChange={(e) => setAuditFilter(e.target.value)}
            />
          </div>
        </div>
        {(snapshot.logs?.items ?? snapshot.audit).length === 0 ? (
          <p className="muted">{t.emptyItems}</p>
        ) : (
          <div className="list-stack">
            {(snapshot.logs?.items ?? snapshot.audit)
              .filter((a) => {
                if (onlyErrors && a.succeeded) return false;
                const q = auditFilter.trim().toLowerCase();
                if (!q) return true;
                return (
                  a.method.toLowerCase().includes(q) ||
                  a.argument_preview.toLowerCase().includes(q) ||
                  a.origin.toLowerCase().includes(q)
                );
              })
              .map((a) => (
              <div key={String(a.id)} className="list-row">
                <div className="row-main">
                  <div className="mono">{a.method}</div>
                  <div className="mono muted">{a.argument_preview}</div>
                  <div className="muted mono">
                    {a.origin} • {a.timestamp}
                  </div>
                </div>
                <span className={`badge ${a.succeeded ? "badge-live" : "badge-danger"}`}>
                  {a.succeeded ? "OK" : "ERR"}
                </span>
              </div>
            ))}
          </div>
        )}
      </section>
    </>
  );
}
