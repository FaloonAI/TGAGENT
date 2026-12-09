import type {
  AccountItem,
  AdminLocale,
  ApprovalItem,
  AuditItem,
  BudgetsResponse,
  ConsentItem,
  ConversationItem,
  ConversationMessage,
  DashboardSnapshot,
  HealthResponse,
  JobItem,
  MemoryItem,
  NotificationItem,
  ProfileItem,
  RunItem,
  SettingsSnapshot,
  StatusResponse,
  SubscriptionItem,
} from "../types/api";

export class ApiClientError extends Error {
  readonly status: number;
  readonly code: string;

  constructor(status: number, code: string, message: string) {
    super(message);
    this.name = "ApiClientError";
    this.status = status;
    this.code = code;
  }
}

export interface AuthCredentials {
  mode: "bearer" | "cookie";
  bearerToken?: string;
  csrfToken?: string;
}

function nextIdempotencyKey(prefix: string): string {
  const suffix =
    typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
      ? crypto.randomUUID()
      : `${Date.now()}-${Math.random().toString(16).slice(2)}`;
  return `${prefix}-${suffix}`;
}

export class AdminApiClient {
  private readonly baseUrl: string;
  private readonly fetchImpl: typeof fetch;

  constructor(baseUrl = "", fetchImpl: typeof fetch = globalThis.fetch.bind(globalThis)) {
    this.baseUrl = baseUrl.replace(/\/+$/, "");
    this.fetchImpl = fetchImpl;
  }

  private async request<T>(
    path: string,
    auth: AuthCredentials,
    locale: AdminLocale,
    options: {
      method?: string;
      body?: Record<string, unknown>;
      idempotencyPrefix?: string;
    } = {}
  ): Promise<T> {
    const method = options.method ?? "GET";
    const headers: Record<string, string> = {
      Accept: "application/json",
      "X-Admin-Locale": locale,
    };

    if (auth.mode === "bearer" && auth.bearerToken) {
      headers.Authorization = `Bearer ${auth.bearerToken}`;
    }
    if (auth.mode === "cookie" && auth.csrfToken) {
      headers["X-CSRF-Token"] = auth.csrfToken;
    }
    if (options.body !== undefined) {
      headers["Content-Type"] = "application/json";
    }
    if (method !== "GET" && options.idempotencyPrefix) {
      headers["Idempotency-Key"] = nextIdempotencyKey(options.idempotencyPrefix);
    }

    const response = await this.fetchImpl(`${this.baseUrl}${path}`, {
      method,
      headers,
      credentials: auth.mode === "cookie" ? "include" : "same-origin",
      body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
    });

    const text = await response.text();
    const parsed = text ? (JSON.parse(text) as Record<string, unknown>) : {};

    if (!response.ok) {
      const errObj = (parsed.error ?? {}) as Record<string, unknown>;
      const code = typeof errObj.code === "string" ? errObj.code : `http_${response.status}`;
      const msg =
        typeof errObj.message === "string"
          ? errObj.message
          : response.statusText || `HTTP ${response.status}`;
      throw new ApiClientError(response.status, code, msg);
    }

    return parsed as T;
  }

  private async requestOptional<T>(
    path: string,
    auth: AuthCredentials,
    locale: AdminLocale,
    fallback: T
  ): Promise<T> {
    try {
      return await this.request<T>(path, auth, locale);
    } catch (err) {
      if (err instanceof ApiClientError && (err.status === 404 || err.status === 503)) {
        return fallback;
      }
      throw err;
    }
  }

  async fetchSnapshot(auth: AuthCredentials, locale: AdminLocale): Promise<DashboardSnapshot> {
    const [
      health,
      status,
      approvals,
      consents,
      budgets,
      profiles,
      subscriptions,
      notifications,
      memory,
      audit,
      jobs,
      accounts,
      conversations,
      runs,
      settingsResp,
    ] = await Promise.all([
      this.request<HealthResponse>("/api/v1/health", auth, locale),
      this.request<StatusResponse>("/api/v1/status", auth, locale),
      this.request<{ items: ApprovalItem[] }>("/api/v1/approvals", auth, locale),
      this.request<{ items: ConsentItem[] }>("/api/v1/consent", auth, locale),
      this.request<BudgetsResponse>("/api/v1/budgets", auth, locale),
      this.request<{ items: ProfileItem[] }>("/api/v1/profiles", auth, locale),
      this.request<{ items: SubscriptionItem[] }>("/api/v1/subscriptions", auth, locale),
      this.request<{ items: NotificationItem[] }>("/api/v1/notifications", auth, locale),
      this.request<{ items: MemoryItem[] }>("/api/v1/memory", auth, locale),
      this.request<{ items: AuditItem[] }>("/api/v1/audit", auth, locale),
      this.requestOptional<{ items: JobItem[] }>("/api/v1/jobs", auth, locale, { items: [] }),
      this.requestOptional<{ items: AccountItem[] }>("/api/v1/accounts", auth, locale, { items: [] }),
      this.requestOptional<{ items: ConversationItem[] }>("/api/v1/conversations", auth, locale, {
        items: [],
      }),
      this.requestOptional<{ items: RunItem[] }>("/api/v1/runs", auth, locale, { items: [] }),
      this.requestOptional<{ settings?: SettingsSnapshot } | SettingsSnapshot>(
        "/api/v1/settings",
        auth,
        locale,
        {}
      ),
    ]);

    const settingsObj =
      settingsResp && typeof settingsResp === "object" && "settings" in settingsResp
        ? (settingsResp.settings ?? null)
        : (settingsResp as SettingsSnapshot);

    return {
      health,
      status,
      approvals: approvals.items ?? [],
      consents: consents.items ?? [],
      budgets,
      profiles: profiles.items ?? [],
      subscriptions: subscriptions.items ?? [],
      notifications: notifications.items ?? [],
      memory: memory.items ?? [],
      audit: audit.items ?? [],
      jobs: jobs.items ?? [],
      accounts: accounts.items ?? [],
      conversations: conversations.items ?? [],
      runs: runs.items ?? [],
      settings: settingsObj && Object.keys(settingsObj).length > 0 ? settingsObj : null,
    };
  }

  async resolveApproval(
    auth: AuthCredentials,
    locale: AdminLocale,
    approvalId: string,
    decision: "approve" | "deny",
    reason = ""
  ): Promise<{ ok: boolean; message: string }> {
    return this.request(`/api/v1/approvals/${encodeURIComponent(approvalId)}/${decision}`, auth, locale, {
      method: "POST",
      body: { reason },
      idempotencyPrefix: `apr-${decision}-${approvalId}`,
    });
  }

  async revokeConsent(
    auth: AuthCredentials,
    locale: AdminLocale,
    consentId: string
  ): Promise<{ ok: boolean; message: string }> {
    return this.request(`/api/v1/consent/${encodeURIComponent(consentId)}/revoke`, auth, locale, {
      method: "POST",
      body: {},
      idempotencyPrefix: `revoke-${consentId}`,
    });
  }

  async emergencyStop(
    auth: AuthCredentials,
    locale: AdminLocale
  ): Promise<{ ok: boolean; message: string; stopped: boolean }> {
    return this.request("/api/v1/stop", auth, locale, {
      method: "POST",
      body: {},
      idempotencyPrefix: "stop",
    });
  }

  async reconcileNotification(
    auth: AuthCredentials,
    locale: AdminLocale,
    notificationId: string,
    confirmedSent = true
  ): Promise<{ ok: boolean; message: string }> {
    return this.request(
      `/api/v1/notifications/${encodeURIComponent(notificationId)}/reconcile`,
      auth,
      locale,
      {
        method: "POST",
        body: { confirmed_sent: confirmedSent },
        idempotencyPrefix: `reconcile-${notificationId}`,
      }
    );
  }

  async startRun(
    auth: AuthCredentials,
    locale: AdminLocale,
    payload: { prompt: string; conversation_id?: string | null; account_id?: string | null }
  ): Promise<{ ok: boolean; message: string; run: RunItem }> {
    return this.request("/api/v1/runs", auth, locale, {
      method: "POST",
      body: {
        prompt: payload.prompt,
        ...(payload.conversation_id ? { conversation_id: payload.conversation_id } : {}),
        ...(payload.account_id ? { account_id: payload.account_id } : {}),
      },
      idempotencyPrefix: "run",
    });
  }

  async getRun(
    auth: AuthCredentials,
    locale: AdminLocale,
    runId: string
  ): Promise<{ run: RunItem }> {
    return this.request(`/api/v1/runs/${encodeURIComponent(runId)}`, auth, locale);
  }

  async getConversationMessages(
    auth: AuthCredentials,
    locale: AdminLocale,
    conversationId: string
  ): Promise<{ conversation_id: string; items: ConversationMessage[] }> {
    return this.request(
      `/api/v1/conversations/${encodeURIComponent(conversationId)}/messages`,
      auth,
      locale
    );
  }

  async createJob(
    auth: AuthCredentials,
    locale: AdminLocale,
    payload: { name: string; prompt: string; schedule_kind: string; schedule_expr: string }
  ): Promise<{ ok: boolean; message: string }> {
    return this.request("/api/v1/jobs", auth, locale, {
      method: "POST",
      body: payload,
      idempotencyPrefix: `job-create-${payload.name}`,
    });
  }

  async toggleJob(
    auth: AuthCredentials,
    locale: AdminLocale,
    jobId: string,
    enabled: boolean
  ): Promise<{ ok: boolean; message: string }> {
    return this.request(`/api/v1/jobs/${encodeURIComponent(jobId)}`, auth, locale, {
      method: "PATCH",
      body: { enabled },
      idempotencyPrefix: `job-toggle-${jobId}-${enabled}`,
    });
  }

  async deleteJob(
    auth: AuthCredentials,
    locale: AdminLocale,
    jobId: string
  ): Promise<{ ok: boolean; message: string }> {
    return this.request(`/api/v1/jobs/${encodeURIComponent(jobId)}`, auth, locale, {
      method: "DELETE",
      idempotencyPrefix: `job-del-${jobId}`,
    });
  }

  async createSubscription(
    auth: AuthCredentials,
    locale: AdminLocale,
    payload: { chat_id: number; event_type: string; scope_key?: string }
  ): Promise<{ ok: boolean; message: string }> {
    return this.request("/api/v1/subscriptions", auth, locale, {
      method: "POST",
      body: payload,
      idempotencyPrefix: `sub-create-${payload.chat_id}`,
    });
  }

  async toggleSubscription(
    auth: AuthCredentials,
    locale: AdminLocale,
    subId: string,
    paused: boolean
  ): Promise<{ ok: boolean; message: string }> {
    return this.request(`/api/v1/subscriptions/${encodeURIComponent(subId)}`, auth, locale, {
      method: "PATCH",
      body: { paused },
      idempotencyPrefix: `sub-toggle-${subId}-${paused}`,
    });
  }

  async updateSettings(
    auth: AuthCredentials,
    locale: AdminLocale,
    payload: Record<string, unknown>
  ): Promise<{ ok: boolean; message: string }> {
    return this.request("/api/v1/settings", auth, locale, {
      method: "PATCH",
      body: payload,
      idempotencyPrefix: "settings-patch",
    });
  }

  async createProfile(
    auth: AuthCredentials,
    locale: AdminLocale,
    payload: { persona_id: string; name: string; locale: AdminLocale }
  ): Promise<{ ok: boolean; message: string }> {
    return this.request("/api/v1/profiles", auth, locale, {
      method: "POST",
      body: payload,
      idempotencyPrefix: `profile-create-${payload.persona_id}`,
    });
  }

  async pauseAccount(
    auth: AuthCredentials,
    locale: AdminLocale,
    accountId: string
  ): Promise<{ ok: boolean; message: string }> {
    return this.request(`/api/v1/accounts/${encodeURIComponent(accountId)}/pause`, auth, locale, {
      method: "POST",
      body: { reason: "web ui pause" },
      idempotencyPrefix: `acct-pause-${accountId}`,
    });
  }

  async resumeAccount(
    auth: AuthCredentials,
    locale: AdminLocale,
    accountId: string
  ): Promise<{ ok: boolean; message: string }> {
    return this.request(`/api/v1/accounts/${encodeURIComponent(accountId)}/resume`, auth, locale, {
      method: "POST",
      body: {},
      idempotencyPrefix: `acct-resume-${accountId}`,
    });
  }
}
