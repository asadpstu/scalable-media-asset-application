import { describe, expect, it } from "vitest";
import { runBatch, toCsv } from "./batch";

describe("runBatch", () => {
  it("never exceeds the concurrency limit and reports every failure", async () => {
    let inFlight = 0;
    let peak = 0;
    const progress: number[] = [];
    const result = await runBatch(
      [1, 2, 3, 4, 5, 6, 7],
      async (n) => {
        inFlight++;
        peak = Math.max(peak, inFlight);
        await Promise.resolve();
        inFlight--;
        if (n % 3 === 0) throw new Error(`no ${n}`);
      },
      { concurrency: 2, onProgress: (done) => progress.push(done) },
    );
    expect(peak).toBe(2);
    expect(result.succeeded.sort()).toEqual([1, 2, 4, 5, 7]);
    expect(result.failed.map((f) => f.item).sort()).toEqual([3, 6]);
    expect(progress).toEqual([1, 2, 3, 4, 5, 6, 7]);
  });

  it("handles an empty list", async () => {
    expect(await runBatch([], async () => undefined)).toEqual({ succeeded: [], failed: [] });
  });
});

describe("toCsv", () => {
  it("quotes fields, escapes quotes and neutralises formulas", () => {
    expect(toCsv([["name", "size"], ['a "b".mp4', 10], ["=HYPERLINK(1)", null]])).toBe(
      '"name","size"\r\n"a ""b"".mp4","10"\r\n"\'=HYPERLINK(1)",""',
    );
  });
});
