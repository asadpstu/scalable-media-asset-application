/**
 * HTTP client for the media API.
 *
 * - Parses RFC 9457 problem documents into `ApiError` (stable `code`, `retryable`, request id).
 * - Retries idempotent requests on 429/502/503/504, honouring `Retry-After`, with jittered backoff.
 * - Sends a fresh `X-Request-ID` per call so UI errors can be matched to server logs.
 * - On a 401 for an authenticated call, refreshes the access token once (single flight,
 *   shared by every caller) and retries; only if that fails does it broadcast
 *   `smas:unauthorized` so the session layer signs out.
 */
export const API_BASE = "/api/v1";
export const UNAUTHORIZED_EVENT = "smas:unauthorized";

export interface ProblemDocument {
  type?: string;
  title?: string;
  status?: number;
  detail?: string;
  code?: string;
  retryable?: boolean;
  request_id?: string;
  errors?: Array<{ loc?: Array<string | number>; msg?: string }>;
}

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly retryable: boolean;
  readonly requestId?: string;
  readonly fieldErrors: ProblemDocument["errors"];

  constructor(status: number, problem: ProblemDocument = {}) {
    super(problem.detail ?? problem.title ?? `Request failed (${status})`);
    this.name = "ApiError";
    this.status = status;
    this.code = problem.code ?? "http_error";
    this.retryable = problem.retryable ?? [429, 502, 503, 504].includes(status);
    this.requestId = problem.request_id;
    this.fieldErrors = problem.errors;
  }

  /** Backwards-compatible alias used by older components. */
  get detail(): string {
    return this.message;
  }
}

export function errorMessage(error: unknown, fallback = "Something went wrong"): string {
  if (error instanceof ApiError) {
    const field = error.fieldErrors?.[0];
    const where = field?.loc?.filter((part) => part !== "body").join(".");
    return field?.msg && where ? `${error.message}: ${where} — ${field.msg}` : error.message;
  }
  // fetch() rejects with a TypeError when the network or CORS blocks the request
  if (error instanceof TypeError) return "Network error: the server could not be reached. Check your connection and try again.";
  return error instanceof Error ? error.message : fallback;
}

const IDEMPOTENT = new Set(["GET", "HEAD", "OPTIONS", "PUT", "DELETE"]);
const RETRY_STATUSES = new Set([429, 502, 503, 504]);

export interface RequestOptions {
  method?: string;
  body?: unknown;
  token?: string;
  headers?: Record<string, string>;
  signal?: AbortSignal;
  /** Retries for idempotent requests (POSTs retry only when an Idempotency-Key is sent or `safe`). */
  retries?: number;
  /** The request has no side effects even though it is a POST (e.g. search). */
  safe?: boolean;
  /** Never try a token refresh for this call (the refresh and logout calls themselves). */
  noRefresh?: boolean;
}

type Refresher = () => Promise<string | null>;
let refresher: Refresher | null = null;
let refreshing: Promise<string | null> | null = null;

/** Registered by the session layer: obtains a fresh access token, or null when signed out. */
export function setTokenRefresher(fn: Refresher | null): void {
  refresher = fn;
}

/** One refresh at a time for the whole page; concurrent 401s share its result. */
export function refreshAccessToken(): Promise<string | null> {
  if (!refresher) return Promise.resolve(null);
  refreshing ??= refresher()
    .catch(() => null)
    .finally(() => {
      refreshing = null;
    });
  return refreshing;
}

export function retryDelayMs(attempt: number, retryAfter: string | null, random = Math.random): number {
  const seconds = retryAfter ? Number(retryAfter) : NaN;
  if (Number.isFinite(seconds) && seconds >= 0) return Math.min(seconds, 30) * 1000;
  const base = Math.min(8000, 250 * 2 ** attempt);
  return base / 2 + random() * (base / 2);
}

const sleep = (ms: number, signal?: AbortSignal) =>
  new Promise<void>((resolve, reject) => {
    const timer = setTimeout(resolve, ms);
    signal?.addEventListener("abort", () => {
      clearTimeout(timer);
      reject(new DOMException("Aborted", "AbortError"));
    });
  });

export async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const method = (options.method ?? "GET").toUpperCase();
  const headers: Record<string, string> = { "X-Request-ID": crypto.randomUUID(), ...(options.headers ?? {}) };
  if (options.token) headers.Authorization = `Bearer ${options.token}`;
  let body: BodyInit | undefined;
  if (options.body !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(options.body);
  }
  const canRetry = IDEMPOTENT.has(method) || Boolean(headers["Idempotency-Key"]) || Boolean(options.safe);
  const maxRetries = canRetry ? (options.retries ?? 2) : 0;
  const url = path.startsWith("http") || path.startsWith("/health") ? path : `${API_BASE}${path}`;

  let refreshed = false;
  for (let attempt = 0; ; attempt += 1) {
    const response = await fetch(url, { method, headers, body, signal: options.signal, credentials: "same-origin" });
    if (response.ok) {
      if (response.status === 204) return undefined as T;
      const type = response.headers.get("content-type") ?? "";
      return (type.includes("json") ? await response.json() : await response.text()) as T;
    }
    if (RETRY_STATUSES.has(response.status) && attempt < maxRetries) {
      await sleep(retryDelayMs(attempt, response.headers.get("Retry-After")), options.signal);
      continue;
    }
    const problem = (await response.json().catch(() => ({}))) as ProblemDocument;
    if (response.status === 401 && options.token && !options.noRefresh) {
      if (!refreshed) {
        refreshed = true;
        const fresh = await refreshAccessToken();
        if (fresh) {
          headers.Authorization = `Bearer ${fresh}`;
          attempt -= 1; // the retry after a refresh does not count against the 429/503 budget
          continue;
        }
      }
      window.dispatchEvent(new Event(UNAUTHORIZED_EVENT));
    }
    throw new ApiError(response.status, problem);
  }
}

/** Compatibility helper: `api(path, token, init)` used by existing pages. */
export function api<T>(path: string, token: string, init: { method?: string; body?: string } = {}): Promise<T> {
  return request<T>(path, {
    method: init.method,
    token,
    body: init.body ? (JSON.parse(init.body) as unknown) : undefined,
  });
}
