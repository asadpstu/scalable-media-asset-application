import { ApiError, errorMessage, retryDelayMs } from "./client";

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
