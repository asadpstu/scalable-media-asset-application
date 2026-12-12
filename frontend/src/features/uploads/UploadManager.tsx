/**
 * App-wide upload manager. Uploads live here, not in a page, so they keep
 * running while the user navigates; progress, speed and time remaining are
 * observable from any screen (activity centre) and every finish or failure
 * raises a notification.
 */
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import type { FrameExtractionMode, ProcessedClipMode, UploadSession } from "@/entities";
import { ApiError, errorMessage } from "@/shared/api/client";
import { formatBytes } from "@/shared/lib/format";
import { useToast } from "@/shared/ui";
import { usePipelineEvents } from "@/entities/pipeline/PipelineEvents";
import { putPart, uploadsApi } from "./api";
import { MultipartUpload, UploadPaused } from "./multipartUpload";
import { listUploads, removeUpload, saveUpload, type PersistedUpload } from "./uploadStore";

export type UploadPhase = "creating" | "uploading" | "paused" | "finalizing" | "processing" | "completed" | "failed" | "cancelled";

export type ProcessingProfile = "standard" | "thumbnail_only" | "upload_only";

export interface UploadOptions {
  assetType: string;
  metadata: Record<string, unknown>;
  profile: ProcessingProfile;
  clipMode: ProcessedClipMode;
  frameMode: FrameExtractionMode;
  frameInterval: number | null;
}

export interface UploadJob {
  key: string;
  uploadId?: string;
  assetId?: string;
  executionId?: string;
  file: File;
  options: UploadOptions;
  phase: UploadPhase;
  percent: number;
  uploadedBytes: number;
  completedParts: number;
  totalParts: number;
  bytesPerSecond: number;
  etaSeconds: number | null;
  error?: string;
  /** The server closed this upload (expired, aborted or failed): resuming is impossible, starting again is not. */
  closed?: boolean;
  startedAt: number;
}

/** Upload states from which no more parts are accepted. */
const CLOSED_STATES = new Set(["expired", "aborted", "failed"]);

function closedMessage(status: string): string {
  return status === "expired"
    ? "This upload expired: unfinished uploads are kept for 24 hours. Start it again to upload the file from the beginning."
    : `This upload was ${status} on the server and cannot continue. Start it again to upload the file from the beginning.`;
}

interface UploadManagerApi {
  jobs: UploadJob[];
  recoverable: PersistedUpload[];
  start: (file: File, options: UploadOptions) => Promise<void>;
  pause: (key: string) => Promise<void>;
  resume: (key: string) => Promise<void>;
  /** Start a closed upload again from the first byte, with the same file and options. */
  restart: (key: string) => Promise<void>;
  cancel: (key: string) => Promise<void>;
  dismiss: (key: string) => void;
  recover: (item: PersistedUpload) => Promise<void>;
  discard: (item: PersistedUpload) => Promise<void>;
}

const UploadContext = createContext<UploadManagerApi | null>(null);
const ACTIVE: UploadPhase[] = ["creating", "uploading", "finalizing"];
const RUN_OUTCOME: Record<string, UploadPhase> = {
  "pipeline.completed": "completed",
  "pipeline.failed": "failed",
  "pipeline.dead_lettered": "failed",
  "pipeline.cancelled": "cancelled",
};

export function isActive(job: UploadJob): boolean {
  return ACTIVE.includes(job.phase);
}

export function UploadManagerProvider({
  token,
  children,
  onOpenPipeline,
  onOpenAsset,
}: {
  token: string;
  children: ReactNode;
  onOpenPipeline: (executionId: string) => void;
  onOpenAsset: (assetId: string) => void;
}) {
  const toast = useToast();
  const { events } = usePipelineEvents();
  const [jobs, setJobs] = useState<UploadJob[]>([]);

  // Uploads hand over to a processing run; its terminal event settles the job,
  // even when the run finished before the upload recorded its execution id.
  const outcomes = useMemo(() => {
    const map = new Map<string, { phase: UploadPhase; error?: string }>();
    for (const event of events) {
      const outcome = RUN_OUTCOME[event.type];
      if (outcome) map.set(event.execution_id, { phase: outcome, error: typeof event.error === "string" ? event.error : undefined });
    }
    return map;
  }, [events]);

  useEffect(() => {
    if (!jobs.some((job) => job.phase === "processing" && job.executionId && outcomes.has(job.executionId))) return;
    setJobs((items) =>
      items.map((job) => {
        const outcome = job.phase === "processing" && job.executionId ? outcomes.get(job.executionId) : undefined;
        return outcome ? { ...job, phase: outcome.phase, error: outcome.error } : job;
      }),
    );
  }, [jobs, outcomes]);
  const [recoverable, setRecoverable] = useState<PersistedUpload[]>([]);
  const engines = useRef(new Map<string, MultipartUpload>());
  const samples = useRef(new Map<string, { time: number; bytes: number; rate: number }>());

  const patch = useCallback((key: string, change: Partial<UploadJob> | ((job: UploadJob) => Partial<UploadJob>)) => {
    setJobs((items) => items.map((job) => (job.key === key ? { ...job, ...(typeof change === "function" ? change(job) : change) } : job)));
  }, []);

  const refreshRecoverable = useCallback(async () => {
    try {
      const stored = await listUploads();
      setRecoverable(stored);
    } catch {
      setRecoverable([]);
    }
  }, []);

  useEffect(() => void refreshRecoverable(), [refreshRecoverable]);

  // Warn before closing the tab while bytes are in flight.
  useEffect(() => {
    const busy = jobs.some(isActive);
    if (!busy) return;
    const onBeforeUnload = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", onBeforeUnload);
    return () => window.removeEventListener("beforeunload", onBeforeUnload);
  }, [jobs]);

  const run = useCallback(
    async (key: string, uploadId: string, file: File) => {
      patch(key, { phase: "uploading", error: undefined });
      samples.current.set(key, { time: performance.now(), bytes: 0, rate: 0 });
      const engine = new MultipartUpload(
        uploadId,
        file,
        {
          getSession: (id) => uploadsApi.get(token, id),
          partUrls: async (id, parts) => (await uploadsApi.partUrls(token, id, parts)).parts,
          putPart,
          recordPart: (id, part, etag, size) => uploadsApi.recordPart(token, id, part, etag, size),
        },
        {
          onProgress: (progress) => {
            const now = performance.now();
            const sample = samples.current.get(key) ?? { time: now, bytes: progress.uploadedBytes, rate: 0 };
            const elapsed = (now - sample.time) / 1000;
            // exponential moving average: steady speed and ETA instead of jitter
            const instant = elapsed > 0 ? Math.max(0, progress.uploadedBytes - sample.bytes) / elapsed : sample.rate;
            const rate = sample.rate ? sample.rate * 0.7 + instant * 0.3 : instant;
            samples.current.set(key, { time: now, bytes: progress.uploadedBytes, rate });
            const remaining = Math.max(0, file.size - progress.uploadedBytes);
            patch(key, {
              percent: progress.percent,
              uploadedBytes: progress.uploadedBytes,
              completedParts: progress.completedParts,
              totalParts: progress.totalParts,
              bytesPerSecond: rate,
              etaSeconds: rate > 0 ? remaining / rate : null,
            });
          },
        },
      );
      engines.current.set(key, engine);
      try {
        await engine.run();
        patch(key, { phase: "finalizing", percent: 100, etaSeconds: 0 });
        const result = await uploadsApi.complete(token, uploadId);
        await removeUpload(uploadId).catch(() => undefined);
        void refreshRecoverable();
        const executionId = result.pipeline_execution?.id;
        patch(key, { phase: executionId ? "processing" : "completed", executionId, assetId: result.asset.id });
        toast.show({
          tone: "success",
          title: "Upload complete",
          description: executionId ? `${file.name} is stored. Processing has started.` : `${file.name} is stored and available.`,
          action: executionId
            ? { label: "Watch processing", onClick: () => onOpenPipeline(executionId) }
            : { label: "Open asset", onClick: () => onOpenAsset(result.asset.id) },
        });
      } catch (caught) {
        if (caught instanceof UploadPaused) {
          patch(key, { phase: "paused", bytesPerSecond: 0, etaSeconds: null });
          return;
        }
        const message = errorMessage(caught, "Upload failed");
        patch(key, { phase: "failed", error: message, bytesPerSecond: 0, etaSeconds: null });
        toast.show({ tone: "danger", title: `Upload failed: ${file.name}`, description: `${message.replace(/[.\s]*$/, ".")} Completed parts are kept, so you can resume.` });
      } finally {
        engines.current.delete(key);
      }
    },
    [onOpenAsset, onOpenPipeline, patch, refreshRecoverable, toast, token],
  );

  const start = useCallback(
    async (file: File, options: UploadOptions) => {
      const key = crypto.randomUUID();
      setJobs((items) => [
        {
          key,
          file,
          options,
          phase: "creating",
          percent: 0,
          uploadedBytes: 0,
          completedParts: 0,
          totalParts: 0,
          bytesPerSecond: 0,
          etaSeconds: null,
          startedAt: Date.now(),
        },
        ...items.filter((job) => isActive(job) || job.phase === "paused" || job.phase === "failed" || Date.now() - job.startedAt < 3_600_000),
      ]);
      try {
        const created = await uploadsApi.create(token, {
          filename: file.name,
          media_type: file.type || "application/octet-stream",
          asset_type: options.assetType,
          size_bytes: file.size,
          metadata: options.metadata,
          processing_profile: options.profile,
          processed_clip_mode: options.clipMode,
          frame_extraction_mode: options.frameMode,
          frame_interval_seconds: options.frameInterval,
        });
        patch(key, { uploadId: created.upload_id, assetId: created.asset_id, totalParts: created.total_parts });
        await saveUpload({
          uploadId: created.upload_id,
          assetId: created.asset_id,
          file,
          assetType: options.assetType,
          metadataText: JSON.stringify(options.metadata),
          processingProfile: options.profile,
          processedClipMode: options.clipMode,
          frameExtractionMode: options.frameMode,
          frameIntervalSeconds: options.frameInterval,
          createdAt: Date.now(),
        }).catch(() => undefined);
        toast.show({ tone: "info", title: "Upload started", description: `${file.name} · ${formatBytes(file.size)} in ${created.total_parts} part(s).` });
        await run(key, created.upload_id, file);
      } catch (caught) {
        const message = errorMessage(caught, "Unable to start the upload");
        patch(key, { phase: "failed", error: message });
        toast.show({ tone: "danger", title: "Upload could not start", description: message });
      }
    },
    [patch, run, toast, token],
  );

  const jobsRef = useRef(jobs);
  jobsRef.current = jobs;
  const find = useCallback((key: string) => jobsRef.current.find((job) => job.key === key), []);

  const pause = useCallback(
    async (key: string) => {
      const job = find(key);
      engines.current.get(key)?.pause();
      patch(key, { phase: "paused", bytesPerSecond: 0, etaSeconds: null });
      if (job?.uploadId) await uploadsApi.pause(token, job.uploadId).catch(() => undefined);
      toast.show({ tone: "info", title: "Upload paused", description: "Completed parts are kept. Resume at any time." });
    },
    [find, patch, toast, token],
  );

  /**
   * Continue an upload from the server's state: finished elsewhere (another tab, or a
   * lost response) → adopt the completion; closed → say so and offer a fresh start;
   * otherwise resume the missing parts.
   */
  const continueUpload = useCallback(
    async (key: string, uploadId: string, file: File, fallback: string) => {
      try {
        const state: UploadSession = await uploadsApi.get(token, uploadId);
        if (state.status === "completed" || state.status === "finalizing") {
          const result = await uploadsApi.complete(token, uploadId); // idempotent: returns the existing asset
          await removeUpload(uploadId).catch(() => undefined);
          const executionId = result.pipeline_execution?.id;
          patch(key, { phase: executionId ? "processing" : "completed", percent: 100, executionId, assetId: result.asset.id, error: undefined });
          return;
        }
        if (CLOSED_STATES.has(state.status)) {
          await removeUpload(uploadId).catch(() => undefined);
          patch(key, { phase: "failed", closed: true, error: closedMessage(state.status), bytesPerSecond: 0, etaSeconds: null });
          return;
        }
        if (state.status === "paused") await uploadsApi.resume(token, uploadId);
        await run(key, uploadId, file);
      } catch (caught) {
        const closed = caught instanceof ApiError && ["upload_closed", "upload_not_resumable", "upload_not_found"].includes(caught.code ?? "");
        patch(key, { phase: "failed", closed, error: closed ? closedMessage("closed") : errorMessage(caught, fallback) });
      }
    },
    [patch, run, token],
  );

  const resume = useCallback(
    async (key: string) => {
      const job = find(key);
      if (!job?.uploadId || job.closed) return;
      await continueUpload(key, job.uploadId, job.file, "Unable to resume");
    },
    [continueUpload, find],
  );

  const restart = useCallback(
    async (key: string) => {
      const job = find(key);
      if (!job) return;
      setJobs((items) => items.filter((item) => item.key !== key));
      await start(job.file, job.options);
    },
    [find, start],
  );

  const cancel = useCallback(
    async (key: string) => {
      const job = find(key);
      engines.current.get(key)?.pause();
      if (job?.uploadId) {
        await uploadsApi.abort(token, job.uploadId).catch(() => undefined);
        await removeUpload(job.uploadId).catch(() => undefined);
      }
      patch(key, { phase: "cancelled", bytesPerSecond: 0, etaSeconds: null });
      void refreshRecoverable();
      toast.show({ tone: "info", title: "Upload cancelled", description: job ? `${job.file.name} was removed from storage.` : undefined });
    },
    [find, patch, refreshRecoverable, toast, token],
  );

  const dismiss = useCallback((key: string) => setJobs((items) => items.filter((job) => job.key !== key || isActive(job))), []);

  const recover = useCallback(
    async (item: PersistedUpload) => {
      const key = crypto.randomUUID();
      const options: UploadOptions = {
        assetType: item.assetType ?? "raw_video",
        metadata: (() => {
          try {
            return JSON.parse(item.metadataText) as Record<string, unknown>;
          } catch {
            return {};
          }
        })(),
        profile: item.processingProfile as ProcessingProfile,
        clipMode: item.processedClipMode as ProcessedClipMode,
        frameMode: item.frameExtractionMode as FrameExtractionMode,
        frameInterval: item.frameIntervalSeconds,
      };
      setJobs((items) => [
        { key, uploadId: item.uploadId, assetId: item.assetId, file: item.file, options, phase: "creating", percent: 0, uploadedBytes: 0, completedParts: 0, totalParts: 0, bytesPerSecond: 0, etaSeconds: null, startedAt: Date.now() },
        ...items,
      ]);
      setRecoverable((items) => items.filter((stored) => stored.uploadId !== item.uploadId));
      await continueUpload(key, item.uploadId, item.file, "This upload can no longer be resumed");
    },
    [continueUpload],
  );

  const discard = useCallback(
    async (item: PersistedUpload) => {
      await uploadsApi.abort(token, item.uploadId).catch(() => undefined);
      await removeUpload(item.uploadId).catch(() => undefined);
      await refreshRecoverable();
      toast.show({ tone: "info", title: "Saved upload discarded", description: item.file.name });
    },
    [refreshRecoverable, toast, token],
  );

  const api = useMemo(
    () => ({ jobs, recoverable, start, pause, resume, restart, cancel, dismiss, recover, discard }),
    [cancel, discard, dismiss, jobs, pause, recover, recoverable, restart, resume, start],
  );
  return <UploadContext.Provider value={api}>{children}</UploadContext.Provider>;
}

export function useUploads(): UploadManagerApi {
  const context = useContext(UploadContext);
  if (!context) throw new Error("useUploads must be used inside <UploadManagerProvider>");
  return context;
}
