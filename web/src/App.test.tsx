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
});
