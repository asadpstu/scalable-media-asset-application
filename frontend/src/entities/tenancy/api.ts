import { request } from "@/shared/api/client";
import type {
  EnforcementRequest,
  EnforcementResult,
  QuotaFields,
  SystemStatus,
  TenantAdmin,
  TenantCreateRequest,
  TenantUsage,
  UserAdmin,
} from "@/entities";

export const adminApi = {
  tenants: (token: string) => request<TenantAdmin[]>("/admin/tenants", { token }),
  createTenant: (token: string, body: TenantCreateRequest) =>
    request<TenantAdmin>("/admin/tenants", { method: "POST", token, body }),
  updateQuota: (token: string, tenant: Pick<TenantAdmin, "id" | "entity_tag">, body: Partial<QuotaFields>) =>
    request<TenantAdmin>(`/admin/tenants/${tenant.id}/quota`, { method: "PATCH", token, body, headers: { "If-Match": tenant.entity_tag } }),
  enforce: (token: string, tenantId: string, body: EnforcementRequest) =>
    request<EnforcementResult>(`/admin/tenants/${tenantId}/enforcement`, { method: "POST", token, body }),
  users: (token: string, tenantId: string) => request<UserAdmin[]>(`/admin/tenants/${tenantId}/users`, { token }),
  /** Disabling signs the user out everywhere at once (sessions and access tokens are revoked). */
  setUserActive: (token: string, userId: string, isActive: boolean) =>
    request<UserAdmin>(`/admin/users/${userId}`, { method: "PATCH", token, body: { is_active: isActive } }),
  systemStatus: (token: string) => request<SystemStatus>("/system/status", { token }),
};

export const tenancyApi = {
  usage: (token: string) => request<TenantUsage>("/tenant/usage", { token }),
};
