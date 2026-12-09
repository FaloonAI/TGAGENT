import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { AdminApiClient } from "./api/client";
import { App } from "./App";
import { MESSAGES } from "./i18n/messages";

interface MockState {
  halted: boolean;
  offline: boolean;
  denyPolicyRevoke: boolean;
  approvals: Array<{
    approval_id: string;
    method: string;
    target: string | null;
    summary: string;
    status: "pending" | "approved" | "denied";
    decided_by: string | null;
    decided_at: string | null;
    reason: string;
  }>;
  consents: Array<{
    consent_id: string;
    subject: string;
    purposes: string[];
    active: boolean;
    granted_at: string;
    expires_at: string | null;
    revoked_at: string | null;
    scope: { actor_id: string };
  }>;
}

function createMockFetch(state: MockState) {
  const calls: Array<{ url: string; method: string; headers: Headers }> = [];

  const mockFetch: typeof fetch = async (input, init) => {
    const url = typeof input === "string" ? input : input.toString();
    const method = init?.method ?? "GET";
    const headers = new Headers(init?.headers);
    calls.push({ url, method, headers });

    if (state.offline) {
      throw new TypeError("NetworkError");
    }

    const authHeader = headers.get("Authorization");
    if (authHeader !== "Bearer test-owner-secret") {
      return new Response(
        JSON.stringify({
          error: { code: "unauthorized", message: "Требуется аутентификация" },
        }),
        { status: 401, headers: { "Content-Type": "application/json" } }
      );
    }

    const locale = headers.get("X-Admin-Locale") === "en" ? "en" : "ru";

    if (url.endsWith("/api/v1/health")) {
      return Response.json({ ok: true, message: "OK", version: "v1" });
    }
    if (url.endsWith("/api/v1/status")) {
      return Response.json({
        ok: true,
        message: locale === "ru" ? "Система работает" : "Running",
        actor: { actor_id: "owner-1", role: "owner", locale },
        status: {
          mode: state.halted ? "halted" : "live",
          connected: !state.halted,
          halted: state.halted,
          components: [
            { name: "telegram", status: state.halted ? "offline" : "ok", detail: "MTProto" },
            { name: "sqlite", status: "ok", detail: "WAL" },
          ],
        },
      });
    }
    if (url.endsWith("/api/v1/approvals")) {
      return Response.json({ items: state.approvals });
    }
    if (url.endsWith("/api/v1/consent")) {
      return Response.json({ items: state.consents });
    }
    if (url.endsWith("/api/v1/budgets")) {
      return Response.json({
        provider: "openai",
        model: "gpt-4o-mini",
        profiles: [{ profile_id: "default", tokens_used: 250, tokens_limit: 1000 }],
        totals: { requests: 4, tokens_used: 250, tokens_limit: 1000 },
      });
    }
    if (url.endsWith("/api/v1/profiles")) {
      return Response.json({
        items: [{ persona_id: "p1", name: "Офисный ассистент", status: "active", locale: "ru" }],
      });
    }
    if (url.endsWith("/api/v1/subscriptions")) {
      return Response.json({
        items: [
          {
            id: "sub-1",
            scope_key: "chat-1",
            chat_id: 101,
            event_type: "channel_post",
            enabled: true,
            paused: state.halted,
          },
        ],
      });
    }
    if (url.endsWith("/api/v1/notifications")) {
      return Response.json({
        items: [
          {
            id: "notif-1",
            state: "unknown_effect",
            scope_key: "chat-1",
            title: "Проверка доставки",
            summary: "<img src=x onerror=alert(1)>",
            created_at: "2026-12-08T10:00:00Z",
          },
        ],
      });
    }
    if (url.endsWith("/api/v1/memory")) {
      return Response.json({
        items: [
          {
            key: "untrusted_fact",
            category: "chat",
            scope_key: "chat-1",
            value: "<script>alert('xss')</script> Недоверенный текст",
            quarantined: true,
            updated_at: "2026-12-08T10:00:00Z",
          },
        ],
      });
    }
    if (url.endsWith("/api/v1/audit")) {
      return Response.json({
        items: [
          {
            id: 1,
            timestamp: "2026-12-08T10:00:00Z",
            run_id: "admin:owner-1",
            method: "admin.status",
            argument_preview: "{}",
            succeeded: true,
            origin: "admin_api",
          },
        ],
      });
    }
    if (url.includes("/api/v1/approvals/") && url.endsWith("/approve") && method === "POST") {
      const id = url.split("/api/v1/approvals/")[1].replace("/approve", "");
      state.approvals = state.approvals.map((a) =>
        a.approval_id === id ? { ...a, status: "approved" } : a
      );
      return Response.json({ ok: true, message: locale === "ru" ? "Одобрено" : "Approved" });
    }
    if (url.includes("/api/v1/approvals/") && url.endsWith("/deny") && method === "POST") {
      const id = url.split("/api/v1/approvals/")[1].replace("/deny", "");
      state.approvals = state.approvals.map((a) =>
        a.approval_id === id ? { ...a, status: "denied" } : a
      );
      return Response.json({ ok: true, message: locale === "ru" ? "Отклонено" : "Denied" });
    }
    if (url.includes("/api/v1/consent/") && url.endsWith("/revoke") && method === "POST") {
      if (state.denyPolicyRevoke) {
        return Response.json(
          { error: { code: "policy_denied", message: "Запрещено политикой" } },
          { status: 403 }
        );
      }
      const id = url.split("/api/v1/consent/")[1].replace("/revoke", "");
      state.consents = state.consents.map((c) =>
        c.consent_id === id ? { ...c, active: false } : c
      );
      return Response.json({ ok: true, message: locale === "ru" ? "Отозвано" : "Revoked" });
    }
    if (url.endsWith("/api/v1/stop") && method === "POST") {
      state.halted = true;
      return Response.json({
        ok: true,
        stopped: true,
        message: locale === "ru" ? "Система остановлена" : "System halted",
      });
    }

    if (url.endsWith("/api/v1/policy") && method === "GET") {
      return Response.json({
        read_only_mode: false,
        non_interactive_decision: "confirm",
        defaults: { read_only: "allow", externally_visible: "confirm" },
        methods: [
          {
            method: "send_message",
            risk: "externally_visible",
            decision: "confirm",
            source: "tier_default",
            from_chat_override: false,
          },
        ],
      });
    }
    if (url.endsWith("/api/v1/policy") && method === "POST") {
      return Response.json({ ok: true, message: "Обновлено" });
    }
    if (url.endsWith("/api/v1/plugins") && method === "GET") {
      return Response.json({
        items: [
          {
            name: "web-search",
            version: "1.0.0",
            description: "Search plugin",
            builtin: true,
            source: "builtin",
            enabled: true,
            ok: true,
            error: "",
            missing_requirements: [],
            tools: [{ name: "web_search", description: "Search web" }],
            config: [],
          },
        ],
      });
    }
    if (url.includes("/api/v1/plugins/") && url.endsWith("/toggle") && method === "POST") {
      return Response.json({ ok: true, message: "Обновлено" });
    }
    if (url.endsWith("/api/v1/logs") && method === "GET") {
      return Response.json({
        items: [
          {
            id: 1,
            timestamp: "2026-12-09T10:00:00Z",
            run_id: "r1",
            method: "admin.status",
            argument_preview: "{}",
            succeeded: true,
            origin: "admin_api",
            level: "info",
          },
        ],
        diagnostics: { mode: "offline", connected: false, components: [] },
      });
    }
    if (url.endsWith("/api/v1/personas") && method === "GET") {
      return Response.json({
        profiles: [{ persona_id: "default", name: "Default", status: "active", locale: "ru" }],
        examples: [
          {
            example_id: "ex-1",
            persona_id: "default",
            scope_key: "profile=default|account=default|chat=*|participant=*",
            user_input: "Привет",
            assistant_reply: "Здравствуйте!",
            source: "owner_authored",
            created_at: "2026-12-09T10:00:00Z",
          },
        ],
        scope_key: "profile=default|account=default|chat=*|participant=*",
      });
    }
    if (url.includes("/api/v1/personas/") && url.endsWith("/examples") && method === "POST") {
      return Response.json({ ok: true, example_id: "ex-2", message: "Добавлено" }, { status: 201 });
    }
    if (url.includes("/api/v1/personas/examples/") && method === "DELETE") {
      return Response.json({ ok: true, removed: true, message: "Удалено" });
    }
    if (url.includes("/api/v1/memory") && method === "DELETE") {
      return Response.json({ ok: true, deleted: true, message: "Удалено" });
    }
    if (url.endsWith("/api/v1/memory/summary/reset") && method === "POST") {
      return Response.json({ ok: true, reset: true, message: "Сброшено" });
    }

    return Response.json({ error: { code: "not_found", message: "Not found" } }, { status: 404 });
  };

  return { mockFetch, calls };
}

function defaultMockState(): MockState {
  return {
    halted: false,
    offline: false,
    denyPolicyRevoke: false,
    approvals: [
      {
        approval_id: "apr-1",
        method: "telegram.send_message",
        target: "chat-1",
        summary: "Отправить отчёт",
        status: "pending",
        decided_by: null,
        decided_at: null,
        reason: "",
      },
      {
        approval_id: "apr-2",
        method: "telegram.forward",
        target: "chat-2",
        summary: "Переслать сообщение",
        status: "pending",
        decided_by: null,
        decided_at: null,
        reason: "",
      },
    ],
    consents: [
      {
        consent_id: "consent-1",
        subject: "Owner Chat",
        purposes: ["auto_reply"],
        active: true,
        granted_at: "2026-12-08T09:00:00Z",
        expires_at: null,
        revoked_at: null,
        scope: { actor_id: "owner-1" },
      },
    ],
  };
}

describe("B16 Web UI", () => {
  it("completes mock API E2E read, approve, deny, revoke, stop and keeps secrets out of storage", async () => {
    const user = userEvent.setup();
    const state = defaultMockState();
    const { mockFetch, calls } = createMockFetch(state);
    const client = new AdminApiClient("http://127.0.0.1:8420", mockFetch);

    if (typeof window.localStorage?.clear === "function") {
      window.localStorage.clear();
    }
    if (typeof window.sessionStorage?.clear === "function") {
      window.sessionStorage.clear();
    }

    const { container } = render(<App client={client} />);

    // Russian default on sign-in screen.
    expect(screen.getByRole("heading", { name: "Вход в консоль администратора" })).toBeInTheDocument();

    const tokenInput = screen.getByLabelText("Bearer-токен (только в памяти)");
    await user.type(tokenInput, "test-owner-secret");
    await user.click(screen.getByRole("button", { name: "Подключиться" }));

    // Live indicator & overview health appear.
    await waitFor(() => {
      expect(screen.getByText("В сети (Live)")).toBeInTheDocument();
    });
    expect(screen.getByRole("navigation", { name: "Разделы панели управления" })).toBeInTheDocument();
    expect(screen.getByText("telegram")).toBeInTheDocument();

    // No secrets persisted in browser storage or rendered into DOM.
    expect(window.localStorage?.length ?? 0).toBe(0);
    expect(window.sessionStorage?.length ?? 0).toBe(0);
    expect(document.cookie).toBe("");
    expect(container.innerHTML).not.toContain("test-owner-secret");

    // Navigate to Approvals & Consent and perform approve + deny + revoke.
    await user.click(screen.getByRole("button", { name: "Одобрения и согласия" }));
    await user.click(screen.getByRole("button", { name: "Одобрить apr-1" }));
    await waitFor(() => expect(state.approvals[0].status).toBe("approved"));

    await user.click(screen.getByRole("button", { name: "Отклонить apr-2" }));
    await waitFor(() => expect(state.approvals[1].status).toBe("denied"));

    // Verify Idempotency-Key was sent on mutation.
    const approveCall = calls.find((c) => c.url.endsWith("/apr-1/approve"));
    expect(approveCall?.headers.get("Idempotency-Key")).toMatch(/^apr-approve-apr-1-/);

    // Server policy denial is surfaced without bypass, then allowed revoke succeeds.
    state.denyPolicyRevoke = true;
    await user.click(screen.getByRole("button", { name: "Отозвать consent-1" }));
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("policy_denied"));
    expect(state.consents[0].active).toBe(true);

    state.denyPolicyRevoke = false;
    await user.click(screen.getByRole("button", { name: "Отозвать consent-1" }));
    await waitFor(() => expect(state.consents[0].active).toBe(false));

    // Check Memory & Audit renders untrusted HTML safely as plain text.
    await user.click(screen.getByRole("button", { name: "Память и аудит" }));
    expect(screen.getByText(/<script>alert\('xss'\)<\/script>/)).toBeInTheDocument();
    expect(container.querySelector("script")).toBeNull();

    // Check Budgets & Profiles.
    await user.click(screen.getByRole("button", { name: "Профили и бюджеты" }));
    expect(screen.getByText("Офисный ассистент")).toBeInTheDocument();
    expect(screen.getByText("250 / 1000 (25%)")).toBeInTheDocument();

    // Switch locale to English and trigger Emergency Stop.
    await user.click(screen.getByRole("button", { name: "Переключить язык интерфейса" }));
    expect(screen.getByRole("button", { name: "Emergency Stop" })).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Emergency Stop" }));
    await user.click(screen.getByRole("button", { name: "Confirm Stop" }));
    await waitFor(() => expect(screen.getByText("Halted")).toBeInTheDocument());
  });

  it("shows explicit offline state when Admin API is unreachable", async () => {
    const state = defaultMockState();
    state.offline = true;
    const { mockFetch } = createMockFetch(state);
    const client = new AdminApiClient("http://127.0.0.1:8420", mockFetch);

    render(<App client={client} initialAuth={{ mode: "bearer", bearerToken: "test-owner-secret" }} />);

    await waitFor(() => {
      expect(screen.getByText("Офлайн")).toBeInTheDocument();
      expect(
        screen.getByText("Сервер недоступен или вернул ошибку сети.")
      ).toBeInTheDocument();
    });
  });

  it("keeps full ru/en translation parity with Russian characters in ru catalog", () => {
    const ruKeys = Object.keys(MESSAGES.ru).sort();
    const enKeys = Object.keys(MESSAGES.en).sort();
    expect(ruKeys).toEqual(enKeys);
    for (const key of ruKeys) {
      const ruVal = MESSAGES.ru[key as keyof typeof MESSAGES.ru];
      const enVal = MESSAGES.en[key as keyof typeof MESSAGES.en];
      expect(ruVal.trim().length).toBeGreaterThan(0);
      expect(enVal.trim().length).toBeGreaterThan(0);
    }
    expect(MESSAGES.ru.emergencyStop).toMatch(/[А-Яа-яЁё]/);
    expect(MESSAGES.ru.approveAction).toMatch(/[А-Яа-яЁё]/);
  });

  it("supports interactive chat run with confirm approval, job CRUD, account pause/resume, and settings", async () => {
    const user = userEvent.setup();
    let runStatus: "waiting_approval" | "completed" = "waiting_approval";
    const approvals = [
      {
        approval_id: "apr-run-1",
        method: "telegram.send_message",
        target: "chat-1",
        summary: "Отправить сообщение",
        status: "pending" as "pending" | "approved" | "denied",
        decided_by: null as string | null,
        decided_at: null,
        reason: "",
      },
    ];
    const jobs: Array<{
      id: string;
      name: string;
      prompt: string;
      schedule_kind: string;
      schedule_expr: string;
      enabled: boolean;
      status: string;
    }> = [];
    const accounts = [{ account_id: "default", state: "connected", paused: false }];
    let savedLocale = "ru";

    const mockFetch: typeof fetch = async (input, init) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = init?.method ?? "GET";
      const body = init?.body ? JSON.parse(String(init.body)) : {};

      if (url.endsWith("/api/v1/health")) {
        return Response.json({ ok: true, message: "OK", version: "v1" });
      }
      if (url.endsWith("/api/v1/status")) {
        return Response.json({
          ok: true,
          message: "OK",
          actor: { actor_id: "owner-1", role: "owner", locale: savedLocale },
          status: { mode: "live", connected: true, halted: false, components: [] },
        });
      }
      if (url.endsWith("/api/v1/approvals")) {
        return Response.json({ items: approvals });
      }
      if (url.endsWith("/api/v1/approvals/apr-run-1/approve") && method === "POST") {
        approvals[0].status = "approved";
        approvals[0].decided_by = "owner-1";
        runStatus = "completed";
        return Response.json({ ok: true, message: "Одобрено" });
      }
      if (url.endsWith("/api/v1/consent")) return Response.json({ items: [] });
      if (url.endsWith("/api/v1/budgets")) {
        return Response.json({
          provider: "openai",
          model: "gpt-4o-mini",
          profiles: [],
          totals: { requests: 0, tokens_used: 0, tokens_limit: 1000 },
        });
      }
      if (url.endsWith("/api/v1/profiles")) return Response.json({ items: [] });
      if (url.endsWith("/api/v1/subscriptions")) return Response.json({ items: [] });
      if (url.endsWith("/api/v1/notifications")) return Response.json({ items: [] });
      if (url.endsWith("/api/v1/memory")) return Response.json({ items: [] });
      if (url.endsWith("/api/v1/audit")) return Response.json({ items: [] });
      if (url.endsWith("/api/v1/accounts")) return Response.json({ items: accounts });
      if (url.endsWith("/api/v1/accounts/default/pause") && method === "POST") {
        accounts[0].paused = true;
        accounts[0].state = "paused";
        return Response.json({ ok: true, message: "Аккаунт приостановлен" });
      }
      if (url.endsWith("/api/v1/accounts/default/resume") && method === "POST") {
        accounts[0].paused = false;
        accounts[0].state = "connected";
        return Response.json({ ok: true, message: "Аккаунт возобновлён" });
      }
      if (url.endsWith("/api/v1/jobs") && method === "GET") return Response.json({ items: jobs });
      if (url.endsWith("/api/v1/jobs") && method === "POST") {
        jobs.push({
          id: "job-1",
          name: body.name,
          prompt: body.prompt,
          schedule_kind: body.schedule_kind,
          schedule_expr: body.schedule_expr,
          enabled: true,
          status: "scheduled",
        });
        return Response.json({ ok: true, message: "Задача создана" }, { status: 201 });
      }
      if (url.endsWith("/api/v1/jobs/job-1") && method === "DELETE") {
        jobs.splice(0, jobs.length);
        return Response.json({ ok: true, message: "Удалено" });
      }
      if (url.endsWith("/api/v1/settings") && method === "GET") {
        return Response.json({ settings: { admin: { locale: savedLocale }, llm: { model: "gpt-4o" } } });
      }
      if (url.endsWith("/api/v1/settings") && method === "PATCH") {
        savedLocale = body.admin?.locale ?? savedLocale;
        return Response.json({ ok: true, message: "Сохранено" });
      }
      if (url.endsWith("/api/v1/conversations")) {
        return Response.json({
          items: [{ id: "conv-1", title: "Web chat", account_id: "default", updated_at: "2026-12-09T00:00:00Z" }],
        });
      }
      if (url.endsWith("/api/v1/conversations/conv-1/messages")) {
        return Response.json({
          conversation_id: "conv-1",
          items: [
            { id: "m1", role: "user", content: "Привет", created_at: "2026-12-09T00:00:00Z" },
            { id: "m2", role: "assistant", content: "Готово <img src=x onerror=alert(1)>", created_at: "2026-12-09T00:00:01Z" },
          ],
        });
      }
      if (url.endsWith("/api/v1/runs") && method === "GET") return Response.json({ items: [] });
      if (url.endsWith("/api/v1/runs") && method === "POST") {
        return Response.json(
          {
            ok: true,
            message: "Запуск поставлен в очередь",
            run: {
              run_id: "run-1",
              prompt: body.prompt,
              actor_id: "owner-1",
              locale: "ru",
              conversation_id: "conv-1",
              account_id: "default",
              status: runStatus,
              answer: "",
              error: "",
              stopped_because: null,
              created_at: "2026-12-09T00:00:00Z",
              finished_at: null,
              pending_approval_ids: ["apr-run-1"],
              events: [],
            },
          },
          { status: 202 }
        );
      }
      if (url.endsWith("/api/v1/runs/run-1")) {
        return Response.json({
          run: {
            run_id: "run-1",
            prompt: "Привет",
            actor_id: "owner-1",
            locale: "ru",
            conversation_id: "conv-1",
            account_id: "default",
            status: runStatus,
            answer: runStatus === "completed" ? "Готово <img src=x onerror=alert(1)>" : "",
            error: "",
            stopped_because: null,
            created_at: "2026-12-09T00:00:00Z",
            finished_at: runStatus === "completed" ? "2026-12-09T00:00:01Z" : null,
            pending_approval_ids: runStatus === "waiting_approval" ? ["apr-run-1"] : [],
            events: [{ kind: "step_started", timestamp: "2026-12-09T00:00:00Z", text: "step 1", data: {} }],
          },
        });
      }
      if (url.endsWith("/api/v1/policy") && method === "GET") {
      return Response.json({
        read_only_mode: false,
        non_interactive_decision: "confirm",
        defaults: { read_only: "allow", externally_visible: "confirm" },
        methods: [
          {
            method: "send_message",
            risk: "externally_visible",
            decision: "confirm",
            source: "tier_default",
            from_chat_override: false,
          },
        ],
      });
    }
    if (url.endsWith("/api/v1/policy") && method === "POST") {
      return Response.json({ ok: true, message: "Обновлено" });
    }
    if (url.endsWith("/api/v1/plugins") && method === "GET") {
      return Response.json({
        items: [
          {
            name: "web-search",
            version: "1.0.0",
            description: "Search plugin",
            builtin: true,
            source: "builtin",
            enabled: true,
            ok: true,
            error: "",
            missing_requirements: [],
            tools: [{ name: "web_search", description: "Search web" }],
            config: [],
          },
        ],
      });
    }
    if (url.includes("/api/v1/plugins/") && url.endsWith("/toggle") && method === "POST") {
      return Response.json({ ok: true, message: "Обновлено" });
    }
    if (url.endsWith("/api/v1/logs") && method === "GET") {
      return Response.json({
        items: [
          {
            id: 1,
            timestamp: "2026-12-09T10:00:00Z",
            run_id: "r1",
            method: "admin.status",
            argument_preview: "{}",
            succeeded: true,
            origin: "admin_api",
            level: "info",
          },
        ],
        diagnostics: { mode: "offline", connected: false, components: [] },
      });
    }
    if (url.endsWith("/api/v1/personas") && method === "GET") {
      return Response.json({
        profiles: [{ persona_id: "default", name: "Default", status: "active", locale: "ru" }],
        examples: [
          {
            example_id: "ex-1",
            persona_id: "default",
            scope_key: "profile=default|account=default|chat=*|participant=*",
            user_input: "Привет",
            assistant_reply: "Здравствуйте!",
            source: "owner_authored",
            created_at: "2026-12-09T10:00:00Z",
          },
        ],
        scope_key: "profile=default|account=default|chat=*|participant=*",
      });
    }
    if (url.includes("/api/v1/personas/") && url.endsWith("/examples") && method === "POST") {
      return Response.json({ ok: true, example_id: "ex-2", message: "Добавлено" }, { status: 201 });
    }
    if (url.includes("/api/v1/personas/examples/") && method === "DELETE") {
      return Response.json({ ok: true, removed: true, message: "Удалено" });
    }
    if (url.includes("/api/v1/memory") && method === "DELETE") {
      return Response.json({ ok: true, deleted: true, message: "Удалено" });
    }
    if (url.endsWith("/api/v1/memory/summary/reset") && method === "POST") {
      return Response.json({ ok: true, reset: true, message: "Сброшено" });
    }

    return Response.json({ error: { code: "not_found", message: "Not found" } }, { status: 404 });
    };

    const client = new AdminApiClient("http://127.0.0.1:8420", mockFetch);
    const { container } = render(
      <App client={client} initialAuth={{ mode: "bearer", bearerToken: "test-owner-secret" }} />
    );

    await waitFor(() => expect(screen.getByText("В сети (Live)")).toBeInTheDocument());

    // Interactive chat run -> confirm -> approve -> history persistence (no HTML injection).
    await user.click(screen.getByRole("button", { name: "Чат и запуски" }));
    await user.type(screen.getByLabelText("Запрос агенту"), "Привет");
    await user.click(screen.getByRole("button", { name: "Запустить" }));

    await waitFor(() => expect(screen.getByText("Требуется подтверждение действия")).toBeInTheDocument());
    await user.click(screen.getByRole("button", { name: "Одобрить" }));

    await waitFor(() => {
      expect(screen.getAllByText(/Готово <img src=x onerror=alert\(1\)>/).length).toBeGreaterThan(0);
    });
    expect(container.querySelector("img")).toBeNull();

    // Jobs CRUD + Account pause/resume + Settings update.
    await user.click(screen.getByRole("button", { name: "Задачи и настройки" }));
    await user.type(screen.getByLabelText("Имя задачи"), "digest");
    await user.type(screen.getByLabelText("Промпт задачи"), "Summarize");
    await user.click(screen.getByRole("button", { name: "Создать задачу" }));
    await waitFor(() => expect(screen.getByText("digest")).toBeInTheDocument());

    await user.click(screen.getByRole("button", { name: "Удалить" }));
    await waitFor(() => expect(screen.queryByText("digest")).toBeNull());

    await user.click(screen.getByRole("button", { name: "Пауза" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Возобновить" })).toBeInTheDocument());

    await user.click(screen.getByRole("button", { name: "Сохранить настройки" }));
    expect(window.localStorage?.length ?? 0).toBe(0);
    expect(window.sessionStorage?.length ?? 0).toBe(0);
  });

  it("switches between AMOLED, Dark, and Light themes", async () => {
    const user = userEvent.setup();
    render(<App />);

    expect(document.documentElement.getAttribute("data-theme")).toBe("dark");
    const amoledBtn = screen.getByRole("button", { name: "AMOLED" });
    const darkBtn = screen.getByRole("button", { name: "Тёмная" });
    const lightBtn = screen.getByRole("button", { name: "Светлая" });

    expect(darkBtn).toHaveAttribute("aria-pressed", "true");
    await user.click(amoledBtn);
    expect(document.documentElement.getAttribute("data-theme")).toBe("amoled");
    expect(amoledBtn).toHaveAttribute("aria-pressed", "true");

    await user.click(lightBtn);
    expect(document.documentElement.getAttribute("data-theme")).toBe("light");
    expect(lightBtn).toHaveAttribute("aria-pressed", "true");

    await user.click(darkBtn);
    expect(document.documentElement.getAttribute("data-theme")).toBe("dark");
    expect(darkBtn).toHaveAttribute("aria-pressed", "true");
  });

  it("supports auth mode switch, secret visibility toggle, and collapsible sidebar", async () => {
    const user = userEvent.setup();
    const state = defaultMockState();
    const { mockFetch } = createMockFetch(state);
    const client = new AdminApiClient("http://127.0.0.1:8420", mockFetch);

    const { container } = render(<App client={client} />);

    const tokenInput = screen.getByLabelText("Bearer-токен (только в памяти)");
    expect(tokenInput).toHaveAttribute("type", "password");
    await user.click(screen.getByRole("button", { name: "Показать токен" }));
    expect(tokenInput).toHaveAttribute("type", "text");

    await user.click(screen.getByRole("button", { name: "Cookie + CSRF" }));
    expect(screen.getByLabelText("CSRF-токен (для cookie-сессии)")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Bearer-токен" }));
    await user.type(screen.getByLabelText("Bearer-токен (только в памяти)"), "test-owner-secret");
    await user.click(screen.getByRole("button", { name: "Подключиться" }));

    await waitFor(() => expect(screen.getByText("В сети (Live)")).toBeInTheDocument());

    const collapseBtn = screen.getByRole("button", { name: "Свернуть боковое меню" });
    expect(collapseBtn).toHaveAttribute("aria-expanded", "true");
    await user.click(collapseBtn);

    const expandBtn = screen.getByRole("button", { name: "Развернуть боковое меню" });
    expect(expandBtn).toHaveAttribute("aria-expanded", "false");
    expect(container.querySelector(".app-frame.is-collapsed")).not.toBeNull();
  });

  it("supports B23 policy matrix, plugins, write-only LLM key, personas, memory, and UI customization", async () => {
    const user = userEvent.setup();
    const state = defaultMockState();
    const { mockFetch, calls } = createMockFetch(state);
    const client = new AdminApiClient("http://127.0.0.1:8420", mockFetch);

    render(
      <App
        client={client}
        initialAuth={{ mode: "bearer", bearerToken: "test-owner-secret" }}
      />
    );

    await waitFor(() => expect(screen.getByText("В сети (Live)")).toBeInTheDocument());
    expect(screen.getByText("Владелец")).toBeInTheDocument();

    // UI accent and density customization via Appearance popover
    await user.click(screen.getByRole("button", { name: "Оформление" }));
    await user.click(screen.getByRole("button", { name: "Акцент: indigo" }));
    expect(document.documentElement.getAttribute("data-accent")).toBe("indigo");
    await user.click(screen.getByRole("button", { name: "Плотность" }));
    expect(document.documentElement.getAttribute("data-density")).toBe("compact");

    // Policy matrix
    await user.click(screen.getByRole("button", { name: "Одобрения и согласия" }));
    expect(screen.getByText("Матрица политик (PermissionEngine)")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Запретить" }));
    expect(calls.some((r) => r.url.endsWith("/api/v1/policy") && r.method === "POST")).toBe(true);

    // Plugins & write-only LLM API key
    await user.click(screen.getByRole("button", { name: "Задачи и настройки" }));
    expect(screen.getByText("Каталог плагинов и инструментов")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Отключить" }));
    expect(calls.some((r) => r.url.includes("/api/v1/plugins/web-search/toggle"))).toBe(true);

    const apiKeyInput = screen.getByLabelText("Новый API-ключ (write-only)") as HTMLInputElement;
    await user.type(apiKeyInput, "sk-write-only-test-key");
    await user.click(screen.getByRole("button", { name: "Сохранить настройки" }));
    expect(apiKeyInput.value).toBe("");

    // Personas examples
    await user.click(screen.getByRole("button", { name: "Профили и бюджеты" }));
    expect(screen.getByText("Примеры ответов персоны")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Удалить" }));
    expect(calls.some((r) => r.url.includes("/api/v1/personas/examples/ex-1"))).toBe(true);

    // Memory delete & summary reset
    await user.click(screen.getByRole("button", { name: "Память и аудит" }));
    await user.click(screen.getByRole("button", { name: "Удалить факт" }));
    await user.click(screen.getByRole("button", { name: "Сбросить сводку" }));
    expect(calls.some((r) => r.url.includes("/api/v1/memory/summary/reset"))).toBe(true);
  });
});
