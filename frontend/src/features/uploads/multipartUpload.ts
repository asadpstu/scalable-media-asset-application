/**
 * Resumable multipart upload engine, independent of React.
 *
 * The server is the source of truth for which parts exist, so a resume (same
 * tab, new tab or after a crash) only sends missing parts. Parts go directly
 * to object storage through presigned URLs; the API only signs and records.
 */
import type { UploadSession } from "@/entities";

export interface UploadTransport {
  getSession(uploadId: string): Promise<UploadSession>;
  partUrls(uploadId: string, partNumbers: number[]): Promise<Array<{ part_number: number; url: string }>>;
  putPart(url: string, body: Blob, signal?: AbortSignal): Promise<string>;
  recordPart(uploadId: string, partNumber: number, etag: string, sizeBytes: number): Promise<unknown>;
}

export interface UploadProgress {
  completedParts: number;
  totalParts: number;
  uploadedBytes: number;
  percent: number;
}

export interface MultipartUploadOptions {
  concurrency?: number;
  maxAttempts?: number;
  /** Presigned URLs are requested in batches to keep them fresh and responses small. */
  urlBatchSize?: number;
  onProgress?: (progress: UploadProgress) => void;
  sleep?: (ms: number) => Promise<void>;
}

export class UploadPaused extends Error {
  constructor() {
    super("Upload paused");
    this.name = "UploadPaused";
  }
}

/** More parallelism for bigger files, bounded by CPU and the browser's ~6 connections per host. */
export function uploadConcurrency(sizeBytes: number, cores = globalThis.navigator?.hardwareConcurrency || 4): number {
  const gib = 1024 ** 3;
  const cpuBudget = Math.max(2, Math.min(8, cores));
  if (sizeBytes >= 5 * gib) return Math.min(6, cpuBudget);
  if (sizeBytes >= gib) return Math.min(5, cpuBudget);
  if (sizeBytes >= 256 * 1024 ** 2) return Math.min(4, cpuBudget);
  return Math.min(3, cpuBudget);
}

export function missingParts(totalParts: number, completed: Iterable<number>): number[] {
  const done = new Set(completed);
  const missing: number[] = [];
  for (let part = 1; part <= totalParts; part += 1) if (!done.has(part)) missing.push(part);
  return missing;
}

export function partRange(partNumber: number, partSize: number, fileSize: number): [number, number] {
  const start = (partNumber - 1) * partSize;
  return [start, Math.min(start + partSize, fileSize)];
}

export class MultipartUpload {
  private controller = new AbortController();
  private paused = false;

  constructor(
    private readonly uploadId: string,
    private readonly file: Blob,
    private readonly transport: UploadTransport,
    private readonly options: MultipartUploadOptions = {},
  ) {}

  pause(): void {
    this.paused = true;
    this.controller.abort();
  }

  /** Upload every missing part. Resolves when all parts are recorded; rejects with UploadPaused on pause. */
  async run(): Promise<UploadSession> {
    this.paused = false;
    this.controller = new AbortController();
    const sleep = this.options.sleep ?? ((ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms)));
    const maxAttempts = this.options.maxAttempts ?? 4;
    const batchSize = this.options.urlBatchSize ?? 250;
    let session = await this.transport.getSession(this.uploadId);
    const partSize = session.part_size_bytes;
    const completed = new Map(session.completed_parts.map((part) => [part.PartNumber, part.size_bytes]));
    const report = () => {
      const uploadedBytes = [...completed.values()].reduce((sum, size) => sum + size, 0);
      this.options.onProgress?.({
        completedParts: completed.size,
        totalParts: session.total_parts,
        uploadedBytes,
        percent: session.total_parts ? Math.round((completed.size / session.total_parts) * 100) : 100,
      });
    };
    report();

    const pending = missingParts(session.total_parts, completed.keys());
    while (pending.length) {
      if (this.paused) throw new UploadPaused();
      const urls = await this.transport.partUrls(this.uploadId, pending.splice(0, batchSize));
      const queue = [...urls];
      let failure: unknown = null;
      const workers = Array.from({ length: Math.min(this.options.concurrency ?? uploadConcurrency(this.file.size), queue.length) }, async () => {
        for (let item = queue.shift(); item && failure === null; item = queue.shift()) {
          const [start, end] = partRange(item.part_number, partSize, this.file.size);
          const body = this.file.slice(start, end);
          for (let attempt = 1; ; attempt += 1) {
            if (this.paused) throw new UploadPaused();
            if (failure !== null) return; // a sibling worker already failed the upload
            try {
              const etag = await this.transport.putPart(item.url, body, this.controller.signal);
              await this.transport.recordPart(this.uploadId, item.part_number, etag, body.size);
              completed.set(item.part_number, body.size);
              report();
              break;
            } catch (error) {
              if (this.paused) throw new UploadPaused();
              if (failure !== null) return;
              if (attempt >= maxAttempts) {
                failure = error;
                this.controller.abort(); // stop in-flight sibling PUTs
                throw error;
              }
              await sleep(Math.min(8000, 400 * 2 ** attempt));
            }
          }
        }
      });
      await Promise.allSettled(workers);
      if (this.paused) throw new UploadPaused();
      if (failure !== null) throw failure;
    }
    session = await this.transport.getSession(this.uploadId);
    return session;
  }
}
