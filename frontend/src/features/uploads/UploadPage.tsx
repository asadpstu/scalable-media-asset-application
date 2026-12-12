import { useMemo, useRef, useState, type DragEvent } from "react";
import { Archive, BarChart3, CheckCircle2, Tags, CloudUpload, FileImage, FileVideo, Film, History, Image, Pause, Play, RefreshCw, Sparkles, Trash2, Upload, X } from "lucide-react";
import type { PageProps } from "@/entities";
import { formatBytes, formatDuration, formatRate, relativeTime } from "@/shared/lib/format";
import { clipModeLabel, frameModeLabel } from "@/entities/pipeline/mediaModes";
import {
  Alert,
  Button,
  Card,
  ChoiceGroup,
  EmptyState,
  Field,
  IconButton,
  PageHeader,
  Progress,
  Select,
  StatusBadge,
  type SelectOption,
} from "@/shared/ui";
import { MetadataEditor, metadataErrors, newRow, rowsToMetadata, type MetadataRow } from "@/entities/asset/MetadataEditor";
import { DEFAULT_PROCESSING, intervalError, ProcessingOptions, type ProcessingSettings } from "@/entities/pipeline/ProcessingOptions";
import { isActive, useUploads, type ProcessingProfile, type UploadJob } from "./UploadManager";

const MAX_BYTES = 10 * 1024 ** 3;
const ASSET_TYPES: SelectOption[] = [
  { value: "raw_video", label: "Raw video", description: "Original footage from a robot or camera", icon: FileVideo },
  { value: "training_clip", label: "Training clip", description: "A video prepared for model training", icon: Film },
  { value: "annotated_image", label: "Annotated image", description: "An image with labels or markup", icon: FileImage },
  { value: "derived_visualization", label: "Visualization", description: "A chart, plot or rendered result", icon: BarChart3 },
  { value: "dataset_export", label: "Dataset export", description: "An archive or data file", icon: Archive },
];

function detectType(file: File | null): string {
  if (!file) return "raw_video";
  if (file.type.startsWith("video/")) return "raw_video";
  if (file.type.startsWith("image/")) return "annotated_image";
  return "derived_visualization";
}

export function UploadPage({ navigate }: PageProps) {
  const uploads = useUploads();
  const inputRef = useRef<HTMLInputElement>(null);
  const [file, setFile] = useState<File | null>(null);
  const [dragging, setDragging] = useState(false);
  const [assetType, setAssetType] = useState("raw_video");
  const [rows, setRows] = useState<MetadataRow[]>(() => [newRow("robot", ""), newRow("task", ""), newRow("camera", "")]);
  const [profile, setProfile] = useState<ProcessingProfile>("standard");
  const [processing, setProcessing] = useState<ProcessingSettings>(DEFAULT_PROCESSING);
  const [starting, setStarting] = useState(false);

  const fileError = file ? (file.size === 0 ? "This file is empty." : file.size > MAX_BYTES ? `Files can be up to ${formatBytes(MAX_BYTES)}; this one is ${formatBytes(file.size)}.` : null) : null;
  const isVideo = Boolean(file?.type.startsWith("video/"));
  const rowErrors = metadataErrors(rows);
  const canStart = Boolean(file) && !fileError && !Object.keys(rowErrors).length && !(profile === "standard" && isVideo && intervalError(processing));

  const choose = (next: File | null) => {
    setFile(next);
    setAssetType(detectType(next));
    if (next && !next.type.startsWith("video/") && !next.type.startsWith("image/")) setProfile("upload_only");
  };

  const onDrop = (event: DragEvent) => {
    event.preventDefault();
    setDragging(false);
    const dropped = event.dataTransfer.files?.[0];
    if (dropped) choose(dropped);
  };

  const start = async () => {
    if (!file || !canStart) return;
    setStarting(true);
    const chosen = file;
    // reset the form at once: the upload continues in the background
    setFile(null);
    if (inputRef.current) inputRef.current.value = "";
    try {
      await uploads.start(chosen, {
        assetType,
        metadata: rowsToMetadata(rows),
        profile,
        clipMode: profile === "standard" && isVideo ? processing.clipMode : "none",
        frameMode: profile === "standard" && isVideo ? processing.frameMode : "none",
        frameInterval: profile === "standard" && isVideo && processing.frameMode === "custom_interval" ? processing.frameInterval : null,
      });
    } finally {
      setStarting(false);
    }
  };

  const steps = useMemo(() => {
    const list = ["Upload in parts straight to storage", "Check the stored size, then register the asset"];
    if (profile === "standard" && isVideo) {
      list.push(`Create ${clipModeLabel(processing.clipMode).toLowerCase()}`);
      list.push(processing.frameMode === "none" ? "Skip frame extraction" : `Extract ${frameModeLabel(processing.frameMode, processing.frameInterval).toLowerCase()}`);
      list.push("Create a thumbnail and link everything in the lineage graph");
    } else if (profile !== "upload_only") {
      list.push("Create a thumbnail and link it in the lineage graph");
    }
    return list;
  }, [isVideo, processing, profile]);

  const jobs = uploads.jobs;
  const running = jobs.filter((job) => isActive(job) || job.phase === "paused");

  return (
    <>
      <PageHeader
        title="Upload media"
        description="Files up to 10 GiB. Uploads keep running while you use the rest of the console."
        info="Files are split into parts and sent straight to object storage in parallel. If the connection drops, completed parts are kept and the upload resumes where it stopped, even after a page reload."
      />

      <div className="upload-layout">
        <div className="stack stack--lg">
          <Card title="Choose a file" step={1} icon={CloudUpload}>
            {!file ? (
              <label
                className="dropzone"
                data-dragging={dragging}
                onDragOver={(event) => {
                  event.preventDefault();
                  setDragging(true);
                }}
                onDragLeave={() => setDragging(false)}
                onDrop={onDrop}
              >
                <input ref={inputRef} type="file" className="sr-only" onChange={(event) => choose(event.target.files?.[0] ?? null)} />
                <span className="dropzone__icon" aria-hidden><Upload size={24} /></span>
                <strong>Drop a file here, or <span className="link">browse</span></strong>
                <span className="muted text-sm">Video, image or any other file · up to 10 GiB</span>
              </label>
            ) : (
              <div className="file-card" data-invalid={Boolean(fileError)}>
                <span className="file-card__icon" aria-hidden>{isVideo ? <FileVideo size={22} /> : <FileImage size={22} />}</span>
                <span className="file-card__body">
                  <strong className="truncate" title={file.name}>{file.name}</strong>
                  <span className="muted text-sm num">{formatBytes(file.size)} · {file.type || "Unknown type"}</span>
                </span>
                <IconButton icon={X} label="Remove file" onClick={() => choose(null)} />
              </div>
            )}
            {fileError && <div style={{ marginTop: 12 }}><Alert tone="danger">{fileError}</Alert></div>}
          </Card>

          <Card
            title="Add details"
            step={2}
            icon={Tags}
            subtitle="Optional. Tags make this file easy to find again."
            info={<>Each tag is a name and a value, for example <b>robot</b> = <b>arm-01</b>. Tags are searchable, and in Assets you can filter exactly by typing <b>robot:arm-01</b>. Numbers and true/false are stored as such. Empty tags are skipped.</>}
          >
            <div className="stack">
              <Field label="Asset type" info="Detected from the file. Change it if the file plays a different role, for example a training clip.">
                {({ id }) => <Select id={id} value={assetType} onChange={setAssetType} options={ASSET_TYPES} />}
              </Field>
              <div className="field">
                <div className="field__label">Tags</div>
                <MetadataEditor rows={rows} onChange={setRows} />
              </div>
            </div>
          </Card>

          <Card title="Processing" step={3} icon={Sparkles} subtitle="What to create from the file after it uploads.">
            <div className="stack">
              <ChoiceGroup
                name="profile"
                label="Processing profile"
                value={profile}
                onChange={setProfile}
                minWidth={168}
                options={[
                  { value: "standard", title: "Full processing", icon: Sparkles, description: "Preview clip, still frames and a thumbnail.", disabled: Boolean(file) && !isVideo && !file?.type.startsWith("image/") },
                  { value: "thumbnail_only", title: "Thumbnail only", icon: Image, description: "One small preview image. Fastest.", disabled: Boolean(file) && !isVideo && !file?.type.startsWith("image/") },
                  { value: "upload_only", title: "Store only", icon: Archive, description: "Keep the file exactly as uploaded." },
                ]}
              />
              {profile === "standard" && (isVideo || !file) && <ProcessingOptions value={processing} onChange={setProcessing} />}
            </div>
          </Card>
        </div>

        <div className="upload-aside">
          <Card title="Summary" icon={CheckCircle2}>
            <div className="stack">
              {file ? (
                <ol className="steps">
                  {steps.map((step) => (
                    <li key={step}>
                      <CheckCircle2 size={16} aria-hidden />
                      <span>{step}</span>
                    </li>
                  ))}
                </ol>
              ) : (
                <p className="muted">Choose a file to see what will happen.</p>
              )}
              <Button variant="primary" size="lg" block icon={Upload} onClick={start} disabled={!canStart} loading={starting}>
                Start upload
              </Button>
              {file && Object.keys(rowErrors).length > 0 && <p className="field__error">Fix the highlighted metadata first.</p>}
            </div>
          </Card>
        </div>
      </div>

      <Card
        title="Uploads"
        icon={History}
        flush
        subtitle={running.length ? `${running.length} in progress` : undefined}
        info="Only uploads started in this browser are listed. Close or reload the tab and unfinished uploads are offered for resumption below."
      >
        {!jobs.length && !uploads.recoverable.length ? (
          <EmptyState icon={CloudUpload} title="Nothing uploaded in this session">Uploads you start appear here with live progress, speed and time remaining.</EmptyState>
        ) : (
          <div>
            {jobs.map((job) => <UploadJobRow key={job.key} job={job} onOpenPipeline={(id) => navigate({ page: "pipelines", id })} onOpenAsset={(id) => navigate({ page: "assets", id })} />)}
            {uploads.recoverable.length > 0 && (
              <>
                <div className="activity__group">Unfinished uploads from an earlier visit</div>
                {uploads.recoverable.map((item) => (
                  <div className="job-row" key={item.uploadId}>
                    <span className="job-row__icon" aria-hidden><RefreshCw size={18} /></span>
                    <span className="job-row__main">
                      <strong className="truncate">{item.file.name}</strong>
                      <span className="muted text-sm num">{formatBytes(item.file.size)} · saved {relativeTime(item.createdAt)}</span>
                    </span>
                    <span className="row">
                      <Button size="sm" variant="primary" icon={Play} onClick={() => void uploads.recover(item)}>Resume</Button>
                      <Button size="sm" variant="ghost" icon={Trash2} onClick={() => void uploads.discard(item)}>Discard</Button>
                    </span>
                  </div>
                ))}
              </>
            )}
          </div>
        )}
      </Card>
    </>
  );
}

function UploadJobRow({ job, onOpenPipeline, onOpenAsset }: { job: UploadJob; onOpenPipeline: (id: string) => void; onOpenAsset: (id: string) => void }) {
  const { pause, resume, cancel, dismiss } = useUploads();
  const active = isActive(job);
  const tone = job.phase === "failed" ? "danger" : job.phase === "paused" ? "warning" : job.phase === "completed" || job.phase === "processing" ? "success" : undefined;
  return (
    <div className="job-row">
      <span className="job-row__icon" aria-hidden>{job.file.type.startsWith("video/") ? <FileVideo size={18} /> : <FileImage size={18} />}</span>
      <span className="job-row__main">
        <span className="row" style={{ gap: 8 }}>
          <strong className="truncate" title={job.file.name}>{job.file.name}</strong>
          <StatusBadge status={job.phase} label={job.phase === "processing" ? "Uploaded · processing" : undefined} />
        </span>
        <Progress
          value={job.phase === "creating" ? 0 : job.percent}
          size="sm"
          tone={tone}
          indeterminate={job.phase === "creating" || job.phase === "finalizing"}
        />
        <span className="job-row__meta num">
          <span>
            {formatBytes(job.uploadedBytes)} of {formatBytes(job.file.size)}
            {job.totalParts > 0 && ` · part ${job.completedParts} of ${job.totalParts}`}
          </span>
          <span>
            {job.phase === "uploading" && job.bytesPerSecond > 0 ? `${formatRate(job.bytesPerSecond)} · ${job.etaSeconds != null ? `${formatDuration(job.etaSeconds)} left` : "estimating…"}` : `${Math.round(job.percent)}%`}
          </span>
        </span>
        {job.error && <span className="field__error">{job.error}</span>}
      </span>
      <span className="row" style={{ gap: 4 }}>
        {job.phase === "uploading" && <Button size="sm" icon={Pause} onClick={() => void pause(job.key)}>Pause</Button>}
        {(job.phase === "paused" || job.phase === "failed") && job.uploadId && <Button size="sm" variant="primary" icon={Play} onClick={() => void resume(job.key)}>Resume</Button>}
        {job.phase === "processing" && job.executionId && <Button size="sm" onClick={() => onOpenPipeline(job.executionId!)}>Watch processing</Button>}
        {job.phase === "completed" && job.assetId && <Button size="sm" onClick={() => onOpenAsset(job.assetId!)}>Open asset</Button>}
        {(active || job.phase === "paused" || job.phase === "failed") && <IconButton icon={X} label="Cancel upload" size="sm" onClick={() => void cancel(job.key)} />}
        {!active && job.phase !== "paused" && job.phase !== "failed" && <IconButton icon={CheckCircle2} label="Clear from list" size="sm" onClick={() => dismiss(job.key)} />}
      </span>
    </div>
  );
}
