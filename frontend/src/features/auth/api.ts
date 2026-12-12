import { request } from "@/shared/api/client";
import type { CurrentUser, SetupStatus, TokenResponse } from "@/entities";

export const authApi = {
  setupStatus: () => request<SetupStatus>("/auth/setup/status", { retries: 3 }),
  setup: (tenantName: string, email: string, password: string) =>
    request<TokenResponse>("/auth/setup", { method: "POST", body: { tenant_name: tenantName, admin_email: email, password } }),
  login: (email: string, password: string) =>
    request<TokenResponse>("/auth/login", { method: "POST", body: { email, password } }),
  me: (token: string) => request<CurrentUser>("/auth/me", { token }),
};
