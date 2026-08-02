import React, { useEffect, useMemo, useRef, useState } from "react";
import {
  CheckCircle2,
  CloudUpload,
  FileVideo,
  Pause,
  Play,
  RotateCcw,
  ShieldCheck,
  Trash2,
} from "lucide-react";
import { api, uploadPart } from "../api";
import { ProgressBar, StatusPill } from "../components/Common";
import { listUploads, removeUpload, saveUpload, type PersistedUpload } from "../lib/uploadStore";
import type {
  FrameExtractionMode,
  ProcessedClipMode,
  UploadCompleteResponse,
  UploadCreateResponse,
  UploadSession,
} from "../types";

interface UploadPageProps {
  token: string;
  onPipeline: (executionId: string) => void;
}

export function UploadPage({ token, onPipeline }: UploadPageProps) {
  const [file, setFile] = useState<File | null>(null);
  const [metadataText, setMetadataText] = useState('{\n  "robot": "Franka Panda",\n  "task": "pick up a red cup",\n  "camera": "front"\n}');
  const [profile, setProfile] = useState("standard");
  const [processedClipMode, setProcessedClipMode] = useState<ProcessedClipMode>("preview_30s");
  const [frameExtractionMode, setFrameExtractionMode] = useState<FrameExtractionMode>("representative");
  const [frameIntervalSeconds, setFrameIntervalSeconds] = useState(5);
  const [session, setSession] = useState<UploadSession | null>(null);
  const [progress, setProgress] = useState(0);
  const [phase, setPhase] = useState("idle");
  const [paused, setPaused] = useState(false);
  const [error, setError] = useState("");
  const [resumable, setResumable] = useState<PersistedUpload[]>([]);
  const pauseRef = useRef(false);
  const abortRef = useRef<AbortController | null>(null);

  const refreshResumable = () => listUploads().then(setResumable).catch(() => setResumable([]));
  useEffect(() => void refreshResumable(), []);

  const assetType = useMemo(() => {
    if (!file) return "raw_video";
    if (file.type.startsWith("video/")) return "raw_video";
    if (file.type.startsWith("image/")) return "annotated_image";
    return "derived_visualization";
  }, [file]);

  const begin = async () => {
    if (!file) return;
    setError("");
    let metadata: Record<string, unknown>;
    try {
      metadata = JSON.parse(metadataText) as Record<string, unknown>;
    } catch {
      setError("Metadata must be valid JSON");
      return;
    }
    setPhase("creating");
    try {
      const created = await api<UploadCreateResponse>("/uploads", token, {
        method: "POST",
        body: JSON.stringify({
          filename: file.name,
          media_type: file.type || "application/octet-stream",
          asset_type: assetType,
          size_bytes: file.size,
          metadata,
          processing_profile: profile,
          processed_clip_mode: processedClipMode,
          frame_extraction_mode: frameExtractionMode,
          frame_interval_seconds: frameExtractionMode === "custom_interval" ? frameIntervalSeconds : null,
        }),
      });
      setSession(created);
      await saveUpload({
        uploadId: created.upload_id,
        assetId: created.asset_id,
        file,
        metadataText,
        processingProfile: profile,
        processedClipMode,
        frameExtractionMode,
        frameIntervalSeconds: frameExtractionMode === "custom_interval" ? frameIntervalSeconds : null,
        createdAt: Date.now(),
      });
      await runUpload(created.upload_id, file);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Unable to start upload");
      setPhase("failed");
    }
  };

  const runUpload = async (uploadId: string, uploadFile: File) => {
    pauseRef.current = false;
    setPaused(false);
    setPhase("uploading");
    abortRef.current = new AbortController();
    try {
      let server = await api<UploadSession>(`/uploads/${uploadId}`, token);
      setSession(server);
      const completed = new Set(server.completed_parts.map((part) => part.PartNumber));
      setProgress(Math.round((completed.size / server.total_parts) * 100));
      const missing: number[] = [];
      for (let part = 1; part <= server.total_parts; part += 1) {
        if (!completed.has(part)) missing.push(part);
      }

      while (missing.length > 0) {
        if (pauseRef.current) {
          setPhase("paused");
          return;
        }
        const batchNumbers = missing.splice(0, 250);
        const urls = await api<{ parts: Array<{ part_number: number; url: string }> }>(
          `/uploads/${uploadId}/part-urls`,
          token,
          { method: "POST", body: JSON.stringify({ part_numbers: batchNumbers }) },
        );
        const queue = [...urls.parts];
        const concurrency = uploadConcurrency(uploadFile.size);
        const workers = Array.from({ length: Math.min(concurrency, queue.length) }, async () => {
          while (queue.length > 0) {
            if (pauseRef.current) return;
            const item = queue.shift();
            if (!item) return;
            const start = (item.part_number - 1) * server.part_size_bytes;
            const end = Math.min(start + server.part_size_bytes, uploadFile.size);
            const body = uploadFile.slice(start, end);
            let lastError: unknown;
            for (let attempt = 1; attempt <= 3; attempt += 1) {
              try {
                const etag = await uploadPart(item.url, body, abortRef.current?.signal);
                await api(`/uploads/${uploadId}/parts/${item.part_number}`, token, {
                  method: "PUT",
                  body: JSON.stringify({ etag, size_bytes: body.size }),
                });
                completed.add(item.part_number);
                setProgress(Math.round((completed.size / server.total_parts) * 100));
                lastError = undefined;
                break;
              } catch (caught) {
                lastError = caught;
                if (pauseRef.current) return;
                await new Promise((resolve) => window.setTimeout(resolve, 350 * 2 ** attempt));
              }
            }
            if (lastError) throw lastError;
          }
        });
        await Promise.all(workers);
        server = await api<UploadSession>(`/uploads/${uploadId}`, token);
        setSession(server);
      }

      setPhase("finalizing");
      const result = await api<UploadCompleteResponse>(`/uploads/${uploadId}/complete`, token, {
        method: "POST",
        body: JSON.stringify({}),
      });
      await removeUpload(uploadId);
      await refreshResumable();
      setProgress(100);
      setPhase(result.pipeline_execution ? "processing" : "completed");
      if (result.pipeline_execution) onPipeline(result.pipeline_execution.id);
    } catch (caught) {
      if (pauseRef.current) return;
      setError(caught instanceof Error ? caught.message : "Upload failed");
      setPhase("failed");
    }
  };

  const pause = async () => {
    if (!session) return;
    pauseRef.current = true;
    abortRef.current?.abort();
    setPaused(true);
    setPhase("paused");
    await api(`/uploads/${session.upload_id}/pause`, token, { method: "POST" }).catch(() => undefined);
  };

  const resume = async () => {
    if (!session || !file) return;
    await api(`/uploads/${session.upload_id}/resume`, token, { method: "POST" });
    await runUpload(session.upload_id, file);
  };

  const resumePersisted = async (item: PersistedUpload) => {
    setFile(item.file);
    setMetadataText(item.metadataText);
    setProfile(item.processingProfile);
    setProcessedClipMode((item.processedClipMode as ProcessedClipMode | undefined) ?? "preview_30s");
    setFrameExtractionMode((item.frameExtractionMode as FrameExtractionMode | undefined) ?? "representative");
    setFrameIntervalSeconds(item.frameIntervalSeconds ?? 5);
    const state = await api<UploadSession>(`/uploads/${item.uploadId}`, token);
    setProcessedClipMode(state.processed_clip_mode);
    setFrameExtractionMode(state.frame_extraction_mode);
    setFrameIntervalSeconds(state.frame_interval_seconds ?? 5);
    setSession(state);
    await runUpload(item.uploadId, item.file);
  };

  const discardPersisted = async (item: PersistedUpload) => {
    await api(`/uploads/${item.uploadId}`, token, { method: "DELETE" }).catch(() => undefined);
    await removeUpload(item.uploadId);
    await refreshResumable();
  };

  return (
    <div className="page-stack">
      <section className="page-intro">
        <div>
          <span className="eyebrow">INGESTION</span>
          <h2>Resumable upload with automatic processing</h2>
          <p>Files upload directly to object storage. Video and image profiles then create real derived assets and lineage in the worker.</p>
        </div>
        <div className="security-note"><ShieldCheck size={18} />Direct multipart S3 upload</div>
      </section>

      {resumable.length > 0 && (
        <section className="surface resumable-section">
          <div className="section-heading"><div><span className="eyebrow">RECOVERY</span><h3>Uploads saved in this browser</h3></div></div>
          <div className="resume-list">
            {resumable.map((item) => (
              <div className="resume-item" key={item.uploadId}>
                <FileVideo size={22} />
                <div><strong>{item.file.name}</strong><small>{formatBytes(item.file.size)} · {new Date(item.createdAt).toLocaleString()}</small></div>
                <button onClick={() => resumePersisted(item)}><RotateCcw size={16} />Resume</button>
                <button className="icon-button danger" onClick={() => discardPersisted(item)}><Trash2 size={16} /></button>
              </div>
            ))}
          </div>
        </section>
      )}

      <div className="upload-layout">
        <section className="surface upload-card">
          <div className="step-label">1 · Select media</div>
          <label
            className={`drop-zone ${file ? "has-file" : ""}`}
            onDragOver={(event) => event.preventDefault()}
            onDrop={(event) => {
              event.preventDefault();
              const dropped = event.dataTransfer.files[0];
              if (dropped) setFile(dropped);
            }}
          >
            <input type="file" accept="video/*,image/*" onChange={(event) => setFile(event.target.files?.[0] ?? null)} />
            <CloudUpload size={44} />
            {file ? (
              <><strong>{file.name}</strong><span>{formatBytes(file.size)} · {file.type || "unknown media type"}</span></>
            ) : (
              <><strong>Drop a video or image here</strong><span>or click to browse · up to 10 GB</span></>
            )}
          </label>

          <div className="step-label">2 · Processing profile</div>
          <div className="profile-grid">
            {[
              ["standard", "Standard ingestion", "Metadata, clip, frames, crop, thumbnail, annotation, contact sheet, and timeline"],
              ["thumbnail_only", "Thumbnail only", "Metadata, one frame, thumbnail, and search indexing"],
              ["upload_only", "Upload only", "Store and register the source without derived processing"],
            ].map(([value, title, description]) => (
              <label className={`profile-option ${profile === value ? "selected" : ""}`} key={value}>
                <input type="radio" name="profile" value={value} checked={profile === value} onChange={() => setProfile(value)} />
                <strong>{title}</strong><span>{description}</span>
              </label>
            ))}
          </div>

          {file?.type.startsWith("video/") && profile === "standard" && (
            <>
              <div className="step-label">3 · Processed clip</div>
              <div className="clip-mode-grid">
                {[
                  ["preview_3s", "3-second preview", "Fastest option for quick catalog playback and validation."],
                  ["preview_30s", "30-second preview", "Recommended default with enough context for review."],
                  ["full", "Full-duration optimized copy", "Transcode the complete video to browser-friendly H.264/AAC with fast-start metadata."],
                  ["none", "Do not generate processed clip", "Keep the original and generate the remaining frames, thumbnails, annotations, and visualizations."],
                ].map(([value, title, description]) => (
                  <label className={`clip-mode-option ${processedClipMode === value ? "selected" : ""}`} key={value}>
                    <input
                      type="radio"
                      name="processed-clip-mode"
                      value={value}
                      checked={processedClipMode === value}
                      onChange={() => setProcessedClipMode(value as ProcessedClipMode)}
                    />
                    <span className="radio-mark" />
                    <span><strong>{title}</strong><small>{description}</small></span>
                  </label>
                ))}
              </div>
              {processedClipMode === "full" && (
                <div className="alert clip-warning">Full-duration transcoding can take several minutes for large videos and consumes additional storage.</div>
              )}

              <div className="step-label">4 · Frame extraction</div>
              <div className="clip-mode-grid frame-mode-grid">
                {[
                  ["representative", "Representative frames", "Extract 3 evenly distributed frames. Best for catalog previews."],
                  ["every_second", "Every second", "Extract one frame per second with a single sequential FFmpeg decode."],
                  ["custom_interval", "Custom interval", "Extract one frame every N seconds."],
                  ["every_frame", "Every video frame", "Extract all decoded source frames. Routed to the isolated large-media worker."],
                  ["none", "Do not extract frames", "Skip frame assets and all frame-derived crops, thumbnails, annotations, and visualizations."],
                ].map(([value, title, description]) => (
                  <label className={`clip-mode-option ${frameExtractionMode === value ? "selected" : ""}`} key={value}>
                    <input
                      type="radio"
                      name="frame-extraction-mode"
                      value={value}
                      checked={frameExtractionMode === value}
                      onChange={() => setFrameExtractionMode(value as FrameExtractionMode)}
                    />
                    <span className="radio-mark" />
                    <span><strong>{title}</strong><small>{description}</small></span>
                  </label>
                ))}
              </div>
              {frameExtractionMode === "custom_interval" && (
                <label className="field-label interval-field">
                  Interval in seconds
                  <input
                    type="number"
                    min="0.1"
                    max="3600"
                    step="0.1"
                    value={frameIntervalSeconds}
                    onChange={(event) => setFrameIntervalSeconds(Math.max(0.1, Number(event.target.value) || 0.1))}
                  />
                  <small>Example: 5 extracts frames at 0s, 5s, 10s, and so on.</small>
                </label>
              )}
              {frameExtractionMode === "every_frame" && (
                <div className="alert clip-warning">Every-frame extraction can create tens of thousands of assets. The backend estimates output count, applies the workspace frame quota, batches S3 and database writes, and rejects unsafe jobs before extraction.</div>
              )}
            </>
          )}

          <div className="step-label">{file?.type.startsWith("video/") && profile === "standard" ? "5" : "3"} · Metadata</div>
          <label className="field-label">JSON metadata<textarea value={metadataText} onChange={(event) => setMetadataText(event.target.value)} rows={8} spellCheck={false} /></label>

          {error && <div className="alert error-alert">{error}</div>}
          <div className="upload-actions">
            {phase === "idle" || phase === "failed" ? (
              <button className="primary-button" disabled={!file} onClick={begin}><CloudUpload size={18} />Start upload</button>
            ) : phase === "uploading" ? (
              <button className="secondary-button" onClick={pause}><Pause size={18} />Pause</button>
            ) : phase === "paused" ? (
              <button className="primary-button" onClick={resume}><Play size={18} />Resume</button>
            ) : null}
          </div>
        </section>

        <aside className="surface upload-status-card">
          <span className="eyebrow">LIVE STATE</span>
          <div className="upload-state-icon">{phase === "completed" ? <CheckCircle2 /> : <CloudUpload />}</div>
          <h3>{phaseTitle(phase)}</h3>
          <p>{phaseDescription(phase)}</p>
          <ProgressBar value={progress} />
          {session && (
            <dl className="status-list">
              <div><dt>Upload ID</dt><dd><code>{session.upload_id.slice(0, 12)}…</code></dd></div>
              <div><dt>Parts</dt><dd>{session.completed_parts.length} / {session.total_parts}</dd></div>
              <div><dt>Profile</dt><dd>{session.processing_profile.replaceAll("_", " ")}</dd></div>
              {session.processing_profile === "standard" && session.asset_type === "raw_video" && (
                <>
                  <div><dt>Processed clip</dt><dd>{clipModeLabel(session.processed_clip_mode)}</dd></div>
                  <div><dt>Frames</dt><dd>{frameModeLabel(session.frame_extraction_mode, session.frame_interval_seconds)}</dd></div>
                </>
              )}
              <div><dt>Status</dt><dd><StatusPill status={phase === "processing" ? "processing" : session.status} /></dd></div>
            </dl>
          )}
          <div className="flow-mini">
            {['Upload', 'Verify', 'Probe', 'Extract', 'Derive', 'Index'].map((item, index) => <React.Fragment key={item}><span className={progress >= index * 16 ? "active" : ""}>{item}</span>{index < 5 && <i>→</i>}</React.Fragment>)}
          </div>
        </aside>
      </div>
    </div>
  );
}

function phaseTitle(phase: string): string {
  return ({
    idle: "Ready to ingest",
    creating: "Creating secure upload",
    uploading: "Uploading parts",
    paused: "Upload paused",
    finalizing: "Finalizing object",
    processing: "Media pipeline started",
    completed: "Upload completed",
    failed: "Action required",
  } as Record<string, string>)[phase] ?? phase;
}

function phaseDescription(phase: string): string {
  return ({
    idle: "Choose a file and processing profile. Nothing is uploaded until you start.",
    creating: "The API is registering the asset and requesting a multipart upload from object storage.",
    uploading: "Parts upload directly to object storage with adaptive concurrency. Each completed ETag is persisted for recovery.",
    paused: "Provider state and completed parts remain intact. Resume whenever the browser is ready.",
    finalizing: "MinIO is atomically assembling the uploaded parts and the API is registering the durable result.",
    processing: "The worker is now generating real derivative files. Pipeline Live View will show each stage.",
    completed: "The source asset is available in the catalog.",
    failed: "Review the error, then resume or start again. Completed parts are not discarded automatically.",
  } as Record<string, string>)[phase] ?? "";
}

function formatBytes(bytes: number): string {
  if (bytes <= 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  const index = Math.min(Math.floor(Math.log(bytes) / Math.log(1024)), units.length - 1);
  return `${(bytes / 1024 ** index).toFixed(index ? 1 : 0)} ${units[index]}`;
}

function clipModeLabel(mode: ProcessedClipMode): string {
  return ({
    preview_3s: "3-second preview",
    preview_30s: "30-second preview",
    full: "Full-duration optimized copy",
    none: "No processed clip",
  } as Record<ProcessedClipMode, string>)[mode];
}

function frameModeLabel(mode: FrameExtractionMode, interval: number | null): string {
  return ({
    representative: "3 representative frames",
    every_second: "1 frame every second",
    custom_interval: `1 frame every ${interval ?? "?"} seconds`,
    every_frame: "Every source frame",
    none: "No frame extraction",
  } as Record<FrameExtractionMode, string>)[mode];
}

function uploadConcurrency(sizeBytes: number): number {
  const gib = 1024 ** 3;
  const cpuBudget = Math.max(2, Math.min(8, navigator.hardwareConcurrency || 4));
  if (sizeBytes >= 5 * gib) return Math.min(6, cpuBudget);
  if (sizeBytes >= gib) return Math.min(5, cpuBudget);
  if (sizeBytes >= 256 * 1024 ** 2) return Math.min(4, cpuBudget);
  return Math.min(3, cpuBudget);
}
