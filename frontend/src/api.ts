import type { DeliveryResponse } from "./types";

const API_BASE = "/api/v1";

export class ApiError extends Error {
  status: number;
  detail: string;

  constructor(status: number, detail: string) {
    super(detail);
    this.status = status;
    this.detail = detail;
  }
}

export async function setupStatus(): Promise<{ setup_required: boolean; application_name: string }> {
  const response = await fetch(`${API_BASE}/auth/setup/status`);
  if (!response.ok) throw new ApiError(response.status, "Unable to check application setup");
  return response.json() as Promise<{ setup_required: boolean; application_name: string }>;
}

export async function setupWorkspace(
  tenantName: string,
  email: string,
  password: string,
): Promise<string> {
  const response = await fetch(`${API_BASE}/auth/setup`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ tenant_name: tenantName, admin_email: email, password }),
  });
  if (!response.ok) {
    const payload = await response.json().catch(() => ({}));
    throw new ApiError(response.status, payload.detail ?? "Unable to create workspace");
  }
  const payload = (await response.json()) as { access_token: string };
  return payload.access_token;
}

export async function login(email: string, password: string): Promise<string> {
  const response = await fetch(`${API_BASE}/auth/login`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ email, password }),
  });
  if (!response.ok) {
    const payload = await response.json().catch(() => ({}));
    throw new ApiError(response.status, payload.detail ?? "Unable to sign in");
  }
  const payload = (await response.json()) as { access_token: string };
  return payload.access_token;
}

export async function api<T>(
  path: string,
  token: string,
  init: RequestInit = {},
): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers: {
      ...(init.body ? { "Content-Type": "application/json" } : {}),
      Authorization: `Bearer ${token}`,
      "X-Request-ID": crypto.randomUUID(),
      ...(init.headers ?? {}),
    },
  });
  if (!response.ok) {
    const payload = await response.json().catch(() => ({}));
    if (response.status === 401) window.dispatchEvent(new Event("smas:unauthorized"));
    throw new ApiError(response.status, payload.detail ?? `Request failed (${response.status})`);
  }
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

export async function downloadAsset(
  assetId: string,
  filename: string,
  token: string,
): Promise<void> {
  const delivery = await api<DeliveryResponse>(`/assets/${assetId}/download`, token);
  if (delivery.delivery_mode !== "proxy") {
    window.open(delivery.url, "_blank", "noopener,noreferrer");
    return;
  }
  const response = await fetch(delivery.url, {
    headers: { Authorization: `Bearer ${token}` },
  });
  if (!response.ok) throw new ApiError(response.status, "Unable to download asset");
  const blob = await response.blob();
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}

export async function uploadPart(
  url: string,
  body: Blob,
  signal?: AbortSignal,
): Promise<string> {
  const response = await fetch(url, { method: "PUT", body, signal });
  if (!response.ok) throw new ApiError(response.status, `Part upload failed (${response.status})`);
  const etag = response.headers.get("ETag");
  if (!etag) throw new ApiError(502, "Object storage did not return an ETag");
  return etag.replaceAll('"', "");
}

export const apiBase = API_BASE;
