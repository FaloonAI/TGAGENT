import { Check, MessageSquare, Play, Radio, Search, ShieldAlert, Terminal, Wrench, X } from "lucide-react";
import { useEffect, useMemo, useState, type FormEvent } from "react";
import type { AdminApiClient, AuthCredentials } from "../api/client";
import type { Messages } from "../i18n/messages";
import type {
  AdminLocale,
  ApprovalItem,
  ConversationItem,
  ConversationMessage,
  RunEvent,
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

function extractMessageText(rawContent: unknown): string {
  if (typeof rawContent === "string") return rawContent;
  if (rawContent && typeof rawContent === "object" && "text" in rawContent) {
    return String((rawContent as { text: unknown }).text);
  }
  return JSON.stringify(rawContent);
}

function formatConversationTitle(rawTitle: string | undefined, id: string, t: Messages): string {
  const title = (rawTitle ?? "").trim();
  if (!title) return id;
  if (title.startsWith("This request came from a Telegram chat")) {
    const match = /chat:\s*([^·\n]+)/i.exec(title);
    const chatName = match?.[1]?.trim() ?? "";
    if (!chatName || chatName.toLowerCase() === "untitled") {
      return `${t.chatTelegramPrefix} · ${t.chatPrivateUntitled}`;
    }
    return `${t.chatTelegramPrefix} · ${chatName}`;
  }
  return title;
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
  const [convSearch, setConvSearch] = useState<string>("");
  const [messages, setMessages] = useState<ConversationMessage[]>([]);
  const [prompt, setPrompt] = useState<string>("");
  const [activeRun, setActiveRun] = useState<RunItem | null>(null);
  const [sseActive, setSseActive] = useState<boolean>(false);
  const [submitting, setSubmitting] = useState<boolean>(false);
  const [runError, setRunError] = useState<string | null>(null);

  const filteredConversations = useMemo(() => {
    const q = convSearch.trim().toLowerCase();
    if (!q) return conversations;
    return conversations.filter(
      (c) =>
        (c.title || "").toLowerCase().includes(q) ||
        c.id.toLowerCase().includes(q) ||
        c.account_id.toLowerCase().includes(q)
    );
  }, [convSearch, conversations]);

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

  const activeRunId = activeRun?.run_id ?? null;
  const activeRunStatus = activeRun?.status ?? null;
  const activeRunConvId = activeRun?.conversation_id ?? null;

  useEffect(() => {
    if (
      !activeRunId ||
      !activeRunStatus ||
      activeRunStatus === "completed" ||
      activeRunStatus === "failed" ||
      activeRunStatus === "cancelled"
    ) {
      setSseActive(false);
      return;
    }

    const controller = new AbortController();
    let fallbackTimer: number | null = null;
    let finished = false;

    const handleTerminal = async (convId: string | null) => {
      if (finished) return;
      finished = true;
      setSseActive(false);
      if (convId) {
        setSelectedConvId(convId);
        const hist = await client
          .getConversationMessages(auth, locale, convId)
          .catch(() => ({ items: [] }));
        setMessages(hist.items ?? []);
      }
      await onRefresh();
    };

    const startPollingFallback = () => {
      if (fallbackTimer !== null || finished) return;
      fallbackTimer = window.setInterval(() => {
        void client
          .getRun(auth, locale, activeRunId)
          .then(async (res) => {
            setActiveRun(res.run);
            if (
              res.run.status === "completed" ||
              res.run.status === "failed" ||
              res.run.status === "cancelled"
            ) {
              if (fallbackTimer !== null) {
                window.clearInterval(fallbackTimer);
                fallbackTimer = null;
              }
              await handleTerminal(res.run.conversation_id);
            } else if (res.run.status === "waiting_approval") {
              await onRefresh();
            }
          })
          .catch(() => {
            // Next interval or manual refresh will recover.
          });
      }, 300);
    };

    if (typeof client.streamRunEvents === "function") {
      setSseActive(true);
      void client
        .streamRunEvents(
          auth,
          locale,
          activeRunId,
          (ev) => {
            if (ev.kind === "run_state" && ev.status) {
              const nextStatus = ev.status as RunItem["status"];
              setActiveRun((prev) =>
                prev
                  ? {
                      ...prev,
                      status: nextStatus,
                      answer: ev.answer ?? prev.answer,
                      error: ev.error ?? prev.error,
                      conversation_id: ev.conversation_id ?? prev.conversation_id,
                    }
                  : prev
              );
              if (
                nextStatus === "completed" ||
                nextStatus === "failed" ||
                nextStatus === "cancelled"
              ) {
                void handleTerminal(ev.conversation_id ?? activeRunConvId);
              }
              return;
            }
            const runEv: RunEvent = {
              kind: ev.kind,
              timestamp: ev.timestamp ?? new Date().toISOString(),
              text: ev.text ?? "",
              data: ev.data ?? {},
            };
            setActiveRun((prev) =>
              prev ? { ...prev, events: [...prev.events, runEv] } : prev
            );
            if (ev.kind === "approval_requested" || ev.kind === "waiting_approval") {
              void onRefresh();
            }
          },
          controller.signal
        )
        .catch(() => {
          if (!controller.signal.aborted) {
            setSseActive(false);
            startPollingFallback();
          }
        });
    } else {
      startPollingFallback();
    }

    return () => {
      controller.abort();
      if (fallbackTimer !== null) {
        window.clearInterval(fallbackTimer);
      }
    };
  }, [activeRunConvId, activeRunId, activeRunStatus, auth, client, locale, onRefresh]);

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
  const toolEvents = (activeRun?.events ?? []).filter(
    (ev) => ev.kind.includes("tool") || Object.keys(ev.data ?? {}).length > 0
  );

  return (
    <div className="chat-workspace-grid">
      <aside className="panel" aria-labelledby="chat-threads-heading">
        <div className="panel-header">
          <h2 id="chat-threads-heading" className="panel-title">
            {t.chatHistoryTitle}
          </h2>
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            onClick={() => setSelectedConvId("")}
          >
            +
          </button>
        </div>
        <div className="field">
          <div className="input-with-action">
            <input
              type="search"
              className="input"
              aria-label={t.chatSearchPlaceholder}
              placeholder={t.chatSearchPlaceholder}
              value={convSearch}
              onChange={(e) => setConvSearch(e.target.value)}
            />
            <Search size={14} className="input-icon-btn" aria-hidden="true" />
          </div>
        </div>
        <div className="chat-thread-list">
          <button
            type="button"
            className={`chat-thread-btn ${selectedConvId === "" ? "is-active" : ""}`}
            onClick={() => setSelectedConvId("")}
          >
            <strong>{t.chatNewConversation}</strong>
            <span className="muted mono">{activeAccount || "default"}</span>
          </button>
          {filteredConversations.map((conv) => (
            <button
              key={conv.id}
              type="button"
              className={`chat-thread-btn ${selectedConvId === conv.id ? "is-active" : ""}`}
              onClick={() => setSelectedConvId(conv.id)}
            >
              <strong>{formatConversationTitle(conv.title, conv.id, t)}</strong>
              <span className="muted mono">{conv.account_id}</span>
            </button>
          ))}
        </div>
      </aside>

      <div className="chat-stage">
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
            {sseActive ? (
              <span className="badge badge-live">
                <Radio size={12} aria-hidden="true" /> {t.chatSseLive}
              </span>
            ) : null}
          </div>

          {messages.length === 0 ? (
            <p className="muted">{t.chatNoMessages}</p>
          ) : (
            <div className="chat-messages-scroll">
              {messages.map((msg) => (
                <div
                  key={msg.id}
                  className={`chat-bubble ${msg.role === "user" ? "is-user" : ""}`}
                >
                  <div className="chat-bubble-meta">
                    <strong className="mono">{msg.role}</strong>
                    <span className="mono">{msg.created_at}</span>
                  </div>
                  <pre className="plain-pre">{extractMessageText(msg.content)}</pre>
                </div>
              ))}
            </div>
          )}

          {pendingApprovals.length > 0 ? (
            <div className="list-stack" aria-labelledby="chat-confirm-heading">
              <h3 id="chat-confirm-heading" className="panel-title">
                {t.chatConfirmationRequired}
              </h3>
              {pendingApprovals.map((item) => (
                <div key={item.approval_id} className="inline-approval-card">
                  <div className="row-main">
                    <strong className="mono">
                      <ShieldAlert size={14} aria-hidden="true" /> {item.method}
                    </strong>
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
          ) : null}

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
            {toolEvents.length > 0 ? (
              <details className="tool-inspector" open>
                <summary>
                  <Wrench size={13} aria-hidden="true" /> {t.chatToolInspector} ({toolEvents.length})
                </summary>
                <div className="list-stack" style={{ marginTop: "8px" }}>
                  {toolEvents.map((ev, idx) => (
                    <div key={`${ev.timestamp}-${idx}`} className="list-row">
                      <div className="row-main">
                        <strong className="mono">{ev.kind}</strong>
                        {ev.text ? <div className="muted">{ev.text}</div> : null}
                        {Object.keys(ev.data ?? {}).length > 0 ? (
                          <pre className="plain-pre">{JSON.stringify(ev.data, null, 2)}</pre>
                        ) : null}
                      </div>
                    </div>
                  ))}
                </div>
              </details>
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
      </div>
    </div>
  );
}
