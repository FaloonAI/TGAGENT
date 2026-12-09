import { Activity, Coins, ShieldCheck, UserCheck } from "lucide-react";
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
  onCreateProfile?: (payload: { persona_id: string; name: string; locale: AdminLocale }) => void;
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
}: DashboardPanelsProps) {
  const [subChatId, setSubChatId] = useState("");
  const [subEventType, setSubEventType] = useState("new_message");
  const [profileId, setProfileId] = useState("");
  const [profileName, setProfileName] = useState("");
  const [auditFilter, setAuditFilter] = useState("");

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
    onCreateProfile({ persona_id: profileId.trim(), name: profileName.trim(), locale: "ru" });
    setProfileId("");
    setProfileName("");
  };
  const pendingApprovals = snapshot.approvals.filter((a) => a.status === "pending").length;
  const activeConsents = snapshot.consents.filter((c) => c.active).length;
  const tokensUsed = snapshot.budgets.totals?.tokens_used ?? 0;
  const tokensLimit = snapshot.budgets.totals?.tokens_limit ?? 0;
  const pct = tokensLimit > 0 ? Math.min(100, Math.round((tokensUsed / tokensLimit) * 100)) : 0;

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
            <div className="metric-value mono">{snapshot.status.actor.role}</div>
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
            <div className="list-stack">
              {components.map((comp) => (
                <div key={comp.name} className="list-row">
                  <div className="row-main">
                    <strong>{comp.name}</strong>
                    {comp.detail ? <div className="muted">{comp.detail}</div> : null}
                  </div>
                  <span
                    className={`badge ${
                      comp.status === "ok"
                        ? "badge-live"
                        : comp.status === "degraded"
                          ? "badge-warn"
                          : "badge-danger"
                    }`}
                  >
                    {comp.status}
                  </span>
                </div>
              ))}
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
          <div className="muted">
            {t.budgetsProvider}: <span className="mono">{snapshot.budgets.provider || "—"}</span> •{" "}
            {t.budgetsModel}: <span className="mono">{snapshot.budgets.model || "—"}</span> •{" "}
            {t.budgetsRequests}: <span className="mono">{snapshot.budgets.totals?.requests ?? 0}</span>
          </div>
          <div className="progress-track" aria-label={t.budgetsTokens}>
            <div className="progress-fill" style={{ width: `${pct}%` }} />
          </div>
          <div className="muted mono" style={{ marginTop: 6 }}>
            {tokensUsed} / {tokensLimit} ({pct}%)
          </div>
        </section>

        <section className="panel" aria-labelledby="profiles-heading">
          <div className="panel-header">
            <h2 id="profiles-heading" className="panel-title">
              {t.profilesTitle}
            </h2>
          </div>
          {onCreateProfile ? (
            <form onSubmit={handleCreateProfile} className="list-stack" style={{ marginBottom: 12 }}>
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
                {m.quarantined ? <span className="badge badge-warn">{t.memoryQuarantined}</span> : null}
              </div>
            ))}
          </div>
        )}
      </section>

      <section className="panel" aria-labelledby="audit-heading">
        <div className="panel-header">
          <h2 id="audit-heading" className="panel-title">
            {t.auditTitle}
          </h2>
          <input
            aria-label={t.auditFilterPlaceholder}
            className="input"
            style={{ maxWidth: 260 }}
            placeholder={t.auditFilterPlaceholder}
            value={auditFilter}
            onChange={(e) => setAuditFilter(e.target.value)}
          />
        </div>
        {snapshot.audit.length === 0 ? (
          <p className="muted">{t.emptyItems}</p>
        ) : (
          <div className="list-stack">
            {snapshot.audit
              .filter((a) => {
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
