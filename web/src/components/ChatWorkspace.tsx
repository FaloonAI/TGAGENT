import { Check, MessageSquare, Play, ShieldAlert, Terminal, X } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import type { AdminApiClient, AuthCredentials } from "../api/client";
import type { Messages } from "../i18n/messages";
import type {
  AdminLocale,
  ApprovalItem,
  ConversationItem,
  ConversationMessage,
  RunItem,
} from "../types/api";

interface ChatWorkspaceProps {
  client: AdminApiClient;
  auth: AuthCredentials;
  locale: AdminLocale;
  t: Messages;
  activeAccount: string;
  conversations: ConversationItem[];
  approvals: ApprovalItem[];
  busyKey: string | null;
  onApprove: (approvalId: string) => void;
  onDeny: (approvalId: string) => void;
  onRefresh: () => Promise<void>;
}

export function ChatWorkspace({
  client,
  auth,
  locale,
  t,
  activeAccount,
  conversations,
  approvals,
  busyKey,
  onApprove,
  onDeny,
  onRefresh,
}: ChatWorkspaceProps) {
  const [selectedConvId, setSelectedConvId] = useState<string>("");
  const [messages, setMessages] = useState<ConversationMessage[]>([]);
  const [prompt, setPrompt] = useState<string>("");
  const [activeRun, setActiveRun] = useState<RunItem | null>(null);
  const [submitting, setSubmitting] = useState<boolean>(false);
  const [runError, setRunError] = useState<string | null>(null);

  useEffect(() => {
    if (!selectedConvId) {
      setMessages([]);
      return;
    }
    let cancelled = false;
    void client
      .getConversationMessages(auth, locale, selectedConvId)
      .then((res) => {
        if (!cancelled) {
          setMessages(res.items ?? []);
        }
      })
      .catch(() => {
        if (!cancelled) {
          setMessages([]);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [auth, client, locale, selectedConvId]);

  useEffect(() => {
    if (
      !activeRun ||
      activeRun.status === "completed" ||
      activeRun.status === "failed" ||
      activeRun.status === "cancelled"
    ) {
      return;
    }
    const timer = window.setInterval(() => {
      void client
        .getRun(auth, locale, activeRun.run_id)
        .then(async (res) => {
          setActiveRun(res.run);
          if (
            res.run.status === "completed" ||
            res.run.status === "failed" ||
            res.run.status === "cancelled"
          ) {
            if (res.run.conversation_id) {
              setSelectedConvId(res.run.conversation_id);
              const hist = await client
                .getConversationMessages(auth, locale, res.run.conversation_id)
                .catch(() => ({ items: [] }));
              setMessages(hist.items ?? []);
            }
            await onRefresh();
          } else if (res.run.status === "waiting_approval") {
            await onRefresh();
          }
        })
        .catch(() => {
          // Next interval or manual refresh will recover.
        });
    }, 250);
    return () => window.clearInterval(timer);
  }, [activeRun, auth, client, locale, onRefresh]);

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault();
    const trimmed = prompt.trim();
    if (!trimmed) return;
    setSubmitting(true);
    setRunError(null);
    try {
      const res = await client.startRun(auth, locale, {
        prompt: trimmed,
        conversation_id: selectedConvId || null,
        account_id: activeAccount || null,
      });
      setActiveRun(res.run);
      setPrompt("");
    } catch (err) {
      setRunError(err instanceof Error ? err.message : t.offlineBanner);
    } finally {
      setSubmitting(false);
    }
  };

  const pendingApprovals = approvals.filter((a) => a.status === "pending");

  return (
    <>
      <section className="panel" aria-labelledby="chat-heading">
        <div className="panel-header">
          <div className="panel-title-wrap">
            <span className="nav-icon-badge" aria-hidden="true">
              <MessageSquare size={15} />
            </span>
            <h2 id="chat-heading" className="panel-title">
              {t.chatTitle}
            </h2>
          </div>
          <div className="controls">
            <select
              className="select"
              aria-label={t.chatHistoryTitle}
              value={selectedConvId}
              onChange={(e) => setSelectedConvId(e.target.value)}
            >
              <option value="">{t.chatNewConversation}</option>
              {conversations.map((conv) => (
                <option key={conv.id} value={conv.id}>
                  {conv.title || conv.id}
                </option>
              ))}
            </select>
          </div>
        </div>

        {runError ? (
          <div className="alert alert-danger" role="alert">
            {runError}
          </div>
        ) : null}

        <form onSubmit={(e) => void handleSubmit(e)}>
          <div className="field">
            <label htmlFor="chat-prompt-input">{t.chatPromptLabel}</label>
            <textarea
              id="chat-prompt-input"
              className="input"
              rows={3}
              placeholder={t.chatPromptPlaceholder}
              value={prompt}
              onChange={(e) => setPrompt(e.target.value)}
              required
            />
          </div>
          <button type="submit" className="btn btn-primary" disabled={submitting}>
            <Play size={14} aria-hidden="true" />
            {submitting ? t.chatSending : t.chatSend}
          </button>
        </form>
      </section>

      {pendingApprovals.length > 0 ? (
        <section className="panel" aria-labelledby="chat-confirm-heading">
          <div className="panel-header">
            <div className="panel-title-wrap">
              <span className="nav-icon-badge" aria-hidden="true">
                <ShieldAlert size={15} />
              </span>
              <h2 id="chat-confirm-heading" className="panel-title">
                {t.chatConfirmationRequired}
              </h2>
            </div>
          </div>
          <div className="list-stack">
            {pendingApprovals.map((item) => (
              <div key={item.approval_id} className="list-row">
                <div className="row-main">
                  <strong className="mono">{item.method}</strong>
                  {item.target ? <div className="muted mono">{item.target}</div> : null}
                  <pre className="muted">{item.summary}</pre>
                </div>
                <div className="row-actions">
                  <button
                    type="button"
                    className="btn btn-primary"
                    disabled={busyKey === `approve:${item.approval_id}`}
                    onClick={() => onApprove(item.approval_id)}
                  >
                    <Check size={14} aria-hidden="true" />
                    {t.approveAction}
                  </button>
                  <button
                    type="button"
                    className="btn btn-danger"
                    disabled={busyKey === `deny:${item.approval_id}`}
                    onClick={() => onDeny(item.approval_id)}
                  >
                    <X size={14} aria-hidden="true" />
                    {t.denyAction}
                  </button>
                </div>
              </div>
            ))}
          </div>
        </section>
      ) : null}

      {activeRun ? (
        <section className="panel" aria-labelledby="chat-events-heading">
          <div className="panel-header">
            <div className="panel-title-wrap">
              <span className="nav-icon-badge" aria-hidden="true">
                <Terminal size={15} />
              </span>
              <h2 id="chat-events-heading" className="panel-title">
                {t.chatEventsTitle} ({activeRun.run_id})
              </h2>
            </div>
            <span className="badge badge-live">{activeRun.status}</span>
          </div>
          {activeRun.answer ? <pre className="plain-pre">{activeRun.answer}</pre> : null}
          {activeRun.error ? (
            <div className="alert alert-danger" role="alert">
              {activeRun.error}
            </div>
          ) : null}
          <div className="list-stack">
            {activeRun.events.map((ev, idx) => (
              <div key={`${ev.timestamp}-${idx}`} className="list-row">
                <div className="row-main">
                  <strong className="mono">{ev.kind}</strong>
                  {ev.text ? <div className="muted">{ev.text}</div> : null}
                </div>
              </div>
            ))}
          </div>
        </section>
      ) : null}

      <section className="panel" aria-labelledby="chat-history-heading">
        <div className="panel-header">
          <h2 id="chat-history-heading" className="panel-title">
            {t.chatHistoryTitle}
          </h2>
        </div>
        {messages.length === 0 ? (
          <p className="muted">{t.emptyItems}</p>
        ) : (
          <div className="list-stack">
            {messages.map((msg) => {
              const rawContent = msg.content as unknown;
              const text =
                typeof rawContent === "string"
                  ? rawContent
                  : rawContent && typeof rawContent === "object" && "text" in rawContent
                    ? String((rawContent as { text: unknown }).text)
                    : JSON.stringify(rawContent);
              return (
                <div key={msg.id} className="list-row">
                  <div className="row-main">
                    <strong className="mono">{msg.role}</strong>
                    <pre className="plain-pre">{text}</pre>
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </section>
    </>
  );
}
