import { ApiError, request } from "@/shared/api/client";
import type { AuthSessionInfo, CurrentUser, SetupStatus, TokenResponse } from "@/entities";

/** Sent on cookie-authenticated calls: a cross-site page cannot add it (CSRF defence). */
const CSRF = { "X-Requested-With": "smas-console" };

async function refresh(): Promise<TokenResponse> {
  const call = () =>
    request<TokenResponse>("/auth/refresh", { method: "POST", headers: CSRF, noRefresh: true, retries: 0 });
  try {
    return await call();
  } catch (error) {
    // Another tab rotated the shared cookie a moment ago: the browser now holds the newer one.
    if (error instanceof ApiError && error.code === "refresh_superseded") {
      await new Promise((resolve) => setTimeout(resolve, 300));
      return call();
    }
    throw error;
  }
}

export const authApi = {
  setupStatus: () => request<SetupStatus>("/auth/setup/status", { retries: 3 }),
  setup: (tenantName: string, email: string, password: string) =>
    request<TokenResponse>("/auth/setup", { method: "POST", body: { tenant_name: tenantName, admin_email: email, password } }),
  login: (email: string, password: string) =>
    request<TokenResponse>("/auth/login", { method: "POST", body: { email, password } }),
  refresh,
  me: (token: string) => request<CurrentUser>("/auth/me", { token }),
  logout: (token: string) => request<void>("/auth/logout", { method: "POST", token, noRefresh: true, retries: 0 }),
  logoutAll: (token: string) => request<void>("/auth/logout-all", { method: "POST", token, noRefresh: true }),
  sessions: (token: string) => request<AuthSessionInfo[]>("/auth/sessions", { token }),
  revokeSession: (token: string, sessionId: string) =>
    request<void>(`/auth/sessions/${encodeURIComponent(sessionId)}`, { method: "DELETE", token }),
  changePassword: (token: string, currentPassword: string, newPassword: string) =>
    request<TokenResponse>("/auth/password", {
      method: "POST",
      token,
      body: { current_password: currentPassword, new_password: newPassword },
    }),
};
