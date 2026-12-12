// Auth and operations contracts.

export interface CurrentUser {
  id: string;
  email: string;
  role: "admin" | "member" | "platform_admin" | string;
  tenant_id: string;
  tenant_name: string;
}

export interface SetupStatus {
  setup_required: boolean;
  application_name?: string;
}

export interface TokenResponse {
  access_token: string;
  token_type: string;
  expires_in_seconds: number;
  session_id?: string | null;
  refresh_expires_in_seconds?: number | null;
}

export interface AuthSessionInfo {
  id: string;
  created_at: string;
  last_used_at: string;
  expires_at: string;
  user_agent?: string | null;
  client_ip?: string | null;
  current: boolean;
}

export interface ReadyComponent {
  healthy: boolean;
  latency_ms?: number;
}

export interface ReadyStatus {
  status: string;
  mode: "normal" | "degraded" | string;
  components: Record<string, ReadyComponent>;
  degraded_capabilities?: string[];
}

export interface DependencyStatus {
  name: string;
  healthy: boolean;
  latency_ms?: number | null;
  detail?: string | null;
}

export interface SystemStatus {
  status: string;
  version: string;
  dependencies: DependencyStatus[];
  outbox_pending: number;
  outbox_oldest_age_seconds: number;
  queue_depths: Record<string, number>;
  pipelines_by_status: Record<string, number>;
  tenants_throttled: number;
}
