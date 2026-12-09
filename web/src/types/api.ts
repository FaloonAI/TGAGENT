export type AdminLocale = "ru" | "en";
export type ThemeMode = "dark" | "amoled" | "light";
export type NavSection =
  | "overview"
  | "chat"
  | "governance"
  | "operations"
  | "profiles"
  | "subscriptions"
  | "memory";

export interface ActorInfo {
  actor_id: string;
  role: "owner" | "operator" | "viewer";
  locale: AdminLocale;
}

export interface HealthResponse {
  ok: boolean;
  message: string;
  version: string;
}

export interface ConnectionComponentHealth {
  name: string;
  status: "ok" | "degraded" | "offline";
  detail?: string;
}

export interface StatusPayload {
  mode?: "live" | "offline" | "halted" | string;
  connected?: boolean;
  halted?: boolean;
  latency_ms?: number | null;
  components?: ConnectionComponentHealth[];
}

export interface StatusResponse {
  ok: boolean;
  message: string;
  actor: ActorInfo;
  status: StatusPayload;
}

export interface ApprovalItem {
  approval_id: string;
  method: string;
  target: string | null;
  summary: string;
  status: "pending" | "approved" | "denied";
  decided_by: string | null;
  decided_at: string | null;
  reason: string;
}

export interface ConsentItem {
  consent_id: string;
  subject: string;
  purposes: string[];
  active: boolean;
  granted_at: string;
  expires_at: string | null;
  revoked_at: string | null;
  scope: {
    actor_id?: string | null;
    chat_id?: number | null;
    purpose?: string | null;
    profile_id?: string | null;
    account_id?: string | null;
  };
}

export interface BudgetProfileItem {
  profile_id: string;
  tokens_used: number;
  tokens_limit: number;
}

export interface BudgetsResponse {
  provider: string;
  model: string;
  profiles: BudgetProfileItem[];
  totals: {
    requests: number;
    tokens_used: number;
    tokens_limit: number;
  };
}

export interface ProfileItem {
  persona_id: string;
  name: string;
  status: string;
  locale: string;
}

export interface SubscriptionItem {
  id: string;
  scope_key: string;
  chat_id: number;
  event_type: string;
  enabled: boolean;
  paused: boolean;
  pause_reason?: string | null;
}

export interface NotificationItem {
  id: string;
  state: string;
  scope_key: string;
  title: string;
  summary: string;
  created_at: string;
}

export interface MemoryItem {
  key: string;
  category: string;
  scope_key: string;
  value: string;
  quarantined: boolean;
  updated_at: string;
}

export interface AuditItem {
  id: number | string;
  timestamp: string;
  run_id: string;
  method: string;
  argument_preview: string;
  succeeded: boolean;
  origin: string;
}

export interface RunEvent {
  kind: string;
  timestamp: string;
  text: string;
  data: Record<string, unknown>;
}

export interface RunItem {
  run_id: string;
  prompt: string;
  actor_id: string;
  locale: string;
  conversation_id: string | null;
  account_id: string | null;
  status: "running" | "waiting_approval" | "completed" | "failed" | "cancelled";
  answer: string;
  error: string;
  stopped_because: string | null;
  created_at: string;
  finished_at: string | null;
  pending_approval_ids: string[];
  events: RunEvent[];
}

export interface ConversationItem {
  id: string;
  title: string;
  account_id: string;
  updated_at: string;
}

export interface ConversationMessage {
  id: string;
  role: string;
  content: string;
  created_at: string;
}

export interface JobItem {
  id: string;
  name: string;
  prompt: string;
  schedule_kind: string;
  schedule_expr: string;
  enabled: boolean;
  status: string;
}

export interface AccountItem {
  account_id: string;
  state: string;
  paused?: boolean;
  connected?: boolean;
  detail?: string;
}

export interface SettingsSnapshot {
  admin?: { locale?: AdminLocale };
  llm?: { provider?: string; model?: string; api_key?: string | null };
  control?: { enabled?: boolean; trigger?: string };
  permissions?: { non_interactive_decision?: string };
}

export interface DashboardSnapshot {
  health: HealthResponse;
  status: StatusResponse;
  approvals: ApprovalItem[];
  consents: ConsentItem[];
  budgets: BudgetsResponse;
  profiles: ProfileItem[];
  subscriptions: SubscriptionItem[];
  notifications: NotificationItem[];
  memory: MemoryItem[];
  audit: AuditItem[];
  jobs: JobItem[];
  accounts: AccountItem[];
  conversations: ConversationItem[];
  runs: RunItem[];
  settings: SettingsSnapshot | null;
}
