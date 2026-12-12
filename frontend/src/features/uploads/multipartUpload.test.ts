import type { UploadSession } from "@/entities";
import { MultipartUpload, UploadPaused, missingParts, partRange, uploadConcurrency, type UploadTransport } from "./multipartUpload";

function session(total: number, done: number[] = [], partSize = 4): UploadSession {
  return {
    upload_id: "u1", asset_id: "a1", filename: "f", media_type: "x", asset_type: "raw_file", status: "uploading",
    processing_profile: "upload_only", processed_clip_mode: "none", frame_extraction_mode: "none", frame_interval_seconds: null,
    part_size_bytes: partSize, total_parts: total, progress_percent: 0, created_at: "", updated_at: "",
    completed_parts: done.map((n) => ({ PartNumber: n, ETag: `e${n}`, size_bytes: partSize })),
  };
}

function fakeTransport(initial: UploadSession, failures: Record<number, number> = {}) {
  const recorded = new Map<number, number>(initial.completed_parts.map((p) => [p.PartNumber, p.size_bytes]));
  const puts: number[] = [];
  const transport: UploadTransport = {
    getSession: async () => ({ ...initial, completed_parts: [...recorded].map(([n, s]) => ({ PartNumber: n, ETag: `e${n}`, size_bytes: s })) }),
    partUrls: async (_id, parts) => parts.map((n) => ({ part_number: n, url: `u${n}` })),
    putPart: async (url) => {
      const n = Number(url.slice(1));
      puts.push(n);
      if ((failures[n] ?? 0) > 0) {
        failures[n] -= 1;
        throw new Error("network");
      }
      return `e${n}`;
    },
    recordPart: async (_id, n, _etag, size) => recorded.set(n, size),
  };
  return { transport, puts, recorded };
}

const noSleep = async () => undefined;

describe("multipart helpers", () => {
  it("computes missing parts and byte ranges", () => {
    expect(missingParts(5, [1, 3])).toEqual([2, 4, 5]);
    expect(partRange(3, 4, 10)).toEqual([8, 10]);
  });

  it("scales concurrency with size within the CPU budget", () => {
    expect(uploadConcurrency(10, 8)).toBe(3);
    expect(uploadConcurrency(6 * 1024 ** 3, 8)).toBe(6);
    expect(uploadConcurrency(6 * 1024 ** 3, 2)).toBe(2);
  });
});

describe("MultipartUpload", () => {
  it("uploads only the parts the server does not have (resume)", async () => {
    const { transport, puts, recorded } = fakeTransport(session(4, [1, 2]));
    const progress: number[] = [];
    await new MultipartUpload("u1", new Blob([new Uint8Array(16)]), transport, { sleep: noSleep, onProgress: (p) => progress.push(p.percent) }).run();
    expect(puts.sort()).toEqual([3, 4]);
    expect([...recorded.keys()].sort()).toEqual([1, 2, 3, 4]);
    expect(progress.at(-1)).toBe(100);
  });

  it("retries a transient part failure", async () => {
    const { transport, puts } = fakeTransport(session(2), { 2: 2 });
    await new MultipartUpload("u1", new Blob([new Uint8Array(8)]), transport, { sleep: noSleep }).run();
    expect(puts.filter((n) => n === 2)).toHaveLength(3);
  });

  it("fails after max attempts without leaving siblings running", async () => {
    const { transport } = fakeTransport(session(3), { 1: 10 });
    await expect(new MultipartUpload("u1", new Blob([new Uint8Array(12)]), transport, { sleep: noSleep, maxAttempts: 2, concurrency: 1 }).run())
      .rejects.toThrow("network");
  });

  it("pauses with UploadPaused", async () => {
    const { transport } = fakeTransport(session(3));
    const upload = new MultipartUpload("u1", new Blob([new Uint8Array(12)]), transport, { sleep: noSleep, concurrency: 1 });
    transport.recordPart = async () => upload.pause();
    await expect(upload.run()).rejects.toBeInstanceOf(UploadPaused);
  });
});
