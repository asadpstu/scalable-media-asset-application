/**
 * Component-test harness: a route-table fetch mock with real Response objects, a
 * controllable SSE stream, and fixture builders shaped exactly like the API schemas.
 * Nothing here sleeps: tests await the DOM with Testing Library's findBy/waitFor.
 */
import { render, type RenderResult } from "@testing-library/react";
import type { ReactElement } from "react";
import { vi } from "vitest";
import type { Asset, CurrentUser } from "@/entities";
import { ToastProvider } from "@/shared/ui";

export interface Call {
  method: string;
  path: string;
  body: unknown;
  headers: Headers;
}

type Handler = (call: Call) => { status?: number; body?: unknown } | Promise<{ status?: number; body?: unknown }>;

export interface Api {
  calls: Call[];
  on: (method: string, path: RegExp | string, handler: Handler | { status?: number; body?: unknown }) => void;
  /** Deliver pipeline events on the live stream (one SSE chunk). */
  emit: (events: Array<Record<string, unknown>>) => void;
  callsTo: (method: string, path: RegExp | string) => Call[];
}

function matches(pattern: RegExp | string, path: string): boolean {
  return typeof pattern === "string" ? path === pattern || path.split("?")[0] === pattern : pattern.test(path);
}

export function mockApi(): Api {
  const routes: Array<{ method: string; path: RegExp | string; handler: Handler }> = [];
  const calls: Call[] = [];
  let push: ((chunk: string) => void) | null = null;
  let nextId = 1;
  const encoder = new TextEncoder();

  vi.stubGlobal("fetch", async (input: RequestInfo | URL, init: RequestInit = {}) => {
    const url = new URL(String(input), "http://console.test");
    const path = `${url.pathname}${url.search}`;
    const method = (init.method ?? "GET").toUpperCase();
    if (url.pathname.endsWith("/pipeline-events/stream")) {
      const stream = new ReadableStream<Uint8Array>({
        start(controller) {
          push = (chunk) => controller.enqueue(encoder.encode(chunk));
          init.signal?.addEventListener("abort", () => controller.error(new DOMException("aborted", "AbortError")));
        },
      });
      return new Response(stream, { status: 200, headers: { "Content-Type": "text/event-stream" } });
    }
    const body = typeof init.body === "string" ? JSON.parse(init.body) : init.body ?? null;
    const call = { method, path, body, headers: new Headers(init.headers) };
    calls.push(call);
    const route = [...routes].reverse().find((r) => r.method === method && matches(r.path, url.pathname + url.search));
    if (!route) {
      return new Response(JSON.stringify({ title: "Not mocked", code: "not_mocked", detail: `${method} ${path}` }), {
        status: 404,
        headers: { "Content-Type": "application/problem+json" },
      });
    }
    const result = await route.handler(call);
    const status = result.status ?? 200;
    if (status === 204 || result.body === undefined) return new Response(null, { status: status === 200 ? 204 : status });
    return new Response(JSON.stringify(result.body), {
      status,
      headers: { "Content-Type": status >= 400 ? "application/problem+json" : "application/json" },
    });
  });

  return {
    calls,
    on: (method, path, handler) =>
      routes.push({ method, path, handler: typeof handler === "function" ? handler : () => handler }),
    emit: (events) => push?.(events.map((event) => `id: ${nextId++}\ndata: ${JSON.stringify(event)}\n\n`).join("")),
    callsTo: (method, path) => calls.filter((call) => call.method === method && matches(path, call.path)),
  };
}

export const USER: CurrentUser = {
  id: "11111111-1111-4111-8111-111111111111",
  email: "operator@example.com",
  role: "admin",
  tenant_id: "22222222-2222-4222-8222-222222222222",
  tenant_name: "Robotics Lab",
};

let assetSeq = 0;
export function asset(overrides: Partial<Asset> = {}): Asset {
  assetSeq += 1;
  const id = `00000000-0000-4000-8000-${String(assetSeq).padStart(12, "0")}`;
  return {
    id,
    tenant_id: USER.tenant_id,
    filename: `clip-${assetSeq}.mp4`,
    asset_type: "raw_video",
    media_type: "video/mp4",
    bucket: "media",
    object_key: `tenants/${USER.tenant_id}/${id}`,
    object_version: "1",
    visibility: "private",
    metadata_schema_version: 1,
    size_bytes: 1024 * assetSeq,
    status: "available",
    created_at: "2026-12-01T10:00:00Z",
    updated_at: "2026-12-01T10:00:00Z",
    metadata: {},
    entity_tag: `"v${assetSeq}"`,
    ...overrides,
  };
}

export function searchResponse(items: Asset[], extra: Record<string, unknown> = {}) {
  return { items, next_cursor: null, total: items.length, search_backend: "postgresql", facets: { asset_type: { raw_video: items.length }, status: { available: items.length } }, ...extra };
}

export function renderWithProviders(ui: ReactElement): RenderResult {
  return render(<ToastProvider>{ui}</ToastProvider>);
}
