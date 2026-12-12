import { ApiError, UNAUTHORIZED_EVENT, errorMessage, request, retryDelayMs, setTokenRefresher } from "./client";

describe("retryDelayMs", () => {
  it("honours Retry-After seconds, capped at 30 s", () => {
    expect(retryDelayMs(0, "2")).toBe(2000);
    expect(retryDelayMs(0, "600")).toBe(30000);
  });

  it("uses jittered exponential backoff otherwise", () => {
    expect(retryDelayMs(0, null, () => 0)).toBe(125);
    expect(retryDelayMs(3, null, () => 1)).toBe(2000);
    expect(retryDelayMs(10, null, () => 1)).toBe(8000);
  });
});

describe("ApiError", () => {
  it("exposes RFC 9457 problem fields", () => {
    const error = new ApiError(409, { detail: "Cycle", code: "lineage_cycle", request_id: "r1" });
    expect(error.message).toBe("Cycle");
    expect(error.code).toBe("lineage_cycle");
    expect(error.retryable).toBe(false);
    expect(new ApiError(503).retryable).toBe(true);
  });

  it("formats the first field error", () => {
    const error = new ApiError(422, { detail: "Invalid request", errors: [{ loc: ["body", "size_bytes"], msg: "too large" }] });
    expect(errorMessage(error)).toBe("Invalid request: size_bytes — too large");
  });
});

describe("token refresh on 401", () => {
  const json = (status: number, body: unknown) =>
    new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

  afterEach(() => {
    setTokenRefresher(null);
    vi.unstubAllGlobals();
  });

  it("refreshes once for concurrent 401s and retries each call with the new token", async () => {
    const seen: string[] = [];
    vi.stubGlobal("fetch", vi.fn(async (_url: string, init: RequestInit) => {
      const auth = (init.headers as Record<string, string>).Authorization;
      seen.push(auth);
      return auth === "Bearer fresh" ? json(200, { ok: true }) : json(401, { code: "invalid_token" });
    }));
    const refresher = vi.fn(async () => {
      await new Promise((resolve) => setTimeout(resolve, 10));
      return "fresh";
    });
    setTokenRefresher(refresher);
    const results = await Promise.all([1, 2, 3].map(() => request<{ ok: boolean }>("/assets", { token: "stale" })));
    expect(results.every((r) => r.ok)).toBe(true);
    expect(refresher).toHaveBeenCalledTimes(1);
    expect(seen.filter((h) => h === "Bearer fresh")).toHaveLength(3);
  });

  it("signs out when the refresh fails", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json(401, { code: "token_revoked" })));
    vi.stubGlobal("window", new EventTarget()); // the suite runs in Node
    setTokenRefresher(async () => null);
    const signedOut = vi.fn();
    window.addEventListener(UNAUTHORIZED_EVENT, signedOut);
    await expect(request("/assets", { token: "revoked" })).rejects.toBeInstanceOf(ApiError);
    expect(signedOut).toHaveBeenCalledTimes(1);
    window.removeEventListener(UNAUTHORIZED_EVENT, signedOut);
  });

  it("never refreshes for anonymous or opted-out calls", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json(401, { code: "invalid_credentials" })));
    const refresher = vi.fn(async () => "fresh");
    setTokenRefresher(refresher);
    await expect(request("/auth/login", { method: "POST", body: {} })).rejects.toBeInstanceOf(ApiError);
    await expect(request("/auth/logout", { method: "POST", token: "t", noRefresh: true })).rejects.toBeInstanceOf(ApiError);
    expect(refresher).not.toHaveBeenCalled();
  });
});
