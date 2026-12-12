import { useId, useMemo, useRef, useState, type DragEvent } from "react";
import { Archive, BarChart3, CheckCircle2, ChevronDown, Tags, CloudUpload, File as FileIcon, FileImage, FileVideo, Film, History, Image, Pause, Play, RefreshCw, Sparkles, Trash2, Upload, X } from "lucide-react";
import type { PageProps } from "@/entities";
import { formatBytes, formatDuration, formatRate, plural, relativeTime } from "@/shared/lib/format";
import { runBatch } from "@/shared/lib/batch";
import { clipModeLabel, frameModeLabel } from "@/entities/pipeline/mediaModes";
import {
  Alert,
  Badge,
  Button,
  Card,
  ChoiceGroup,
  EmptyState,
  IconButton,
  PageHeader,
  Progress,
  Select,
  StatusBadge,
  useToast,
  type SelectOption,
} from "@/shared/ui";
import { MetadataEditor, metadataErrors, newRow, rowsToMetadata, type MetadataRow } from "@/entities/asset/MetadataEditor";
import { DEFAULT_PROCESSING, intervalError, ProcessingOptions, type ProcessingSettings } from "@/entities/pipeline/ProcessingOptions";
import { isActive, useUploads, type ProcessingProfile, type UploadJob } from "./UploadManager";
import { addFiles, groupCounts, MAX_BYTES, MAX_FILES, optionsFor, profilesFor, type FileKind, type PlannedFile } from "./uploadPlan";

const ASSET_TYPES: SelectOption[] = [
  { value: "raw_video", label: "Raw video", description: "Original footage from a robot or camera", icon: FileVideo },
  { value: "training_clip", label: "Training clip", description: "A video prepared for model training", icon: Film },
  { value: "annotated_image", label: "Annotated image", description: "An image with labels or markup", icon: FileImage },
  { value: "derived_visualization", label: "Visualization", description: "A chart, plot or rendered result", icon: BarChart3 },
  { value: "dataset_export", label: "Dataset export", description: "An archive or data file", icon: Archive },
];

const KIND_ICON: Record<FileKind, typeof FileVideo> = { video: FileVideo, image: FileImage, other: FileIcon };
const KIND_LABEL: Record<FileKind, string> = { video: "Videos", image: "Images", other: "Other files" };
const DEFAULT_PROFILES: Record<FileKind, ProcessingProfile> = { video: "standard", image: "thumbnail_only", other: "upload_only" };
/** Files transferred at once; each file also uploads its parts in parallel. */
const FILE_CONCURRENCY = 2;

const PROFILE_CHOICES: Record<FileKind, Array<{ value: ProcessingProfile; title: string; icon: typeof Sparkles; description: string }>> = {
  video: [
    { value: "standard", title: "Full processing", icon: Sparkles, description: "Preview clip, still frames and a thumbnail." },
    { value: "thumbnail_only", title: "Thumbnail only", icon: Image, description: "One small preview image. Fastest." },
    { value: "upload_only", title: "Store only", icon: Archive, description: "Keep the files exactly as uploaded." },
  ],
  image: [
    { value: "thumbnail_only", title: "Thumbnail", icon: Image, description: "A small preview linked in the lineage graph." },
    { value: "upload_only", title: "Store only", icon: Archive, description: "Keep the images exactly as uploaded." },
  ],
  other: [{ value: "upload_only", title: "Store only", icon: Archive, description: "Stored as uploaded; no media processing applies." }],
};

export function UploadPage({ navigate }: PageProps) {
  const uploads = useUploads();
  const toast = useToast();
  const inputRef = useRef<HTMLInputElement>(null);
  const [files, setFiles] = useState<PlannedFile[]>([]);
  const [dragging, setDragging] = useState(false);
  const [rows, setRows] = useState<MetadataRow[]>(() => [newRow("robot", ""), newRow("task", ""), newRow("camera", "")]);
  const [tagsOpen, setTagsOpen] = useState(false);
  const tagsPanelId = useId();
  const [profiles, setProfiles] = useState<Record<FileKind, ProcessingProfile>>(DEFAULT_PROFILES);
  const [processing, setProcessing] = useState<ProcessingSettings>(DEFAULT_PROCESSING);
  const [waiting, setWaiting] = useState<PlannedFile[]>([]);

  const groups = groupCounts(files);
  const kinds = (Object.keys(groups) as FileKind[]).filter((kind) => groups[kind].count > 0);
  const invalid = files.filter((item) => item.error);
  const rowErrors = metadataErrors(rows);
  const filledTags = Object.keys(rowsToMetadata(rows)).length;
  const tagsShown = tagsOpen || Object.keys(rowErrors).length > 0; // never hide a tag that blocks the upload
  const videoNeedsInterval = groups.video.count > 0 && profiles.video === "standard" && Boolean(intervalError(processing));
  const totalBytes = files.reduce((sum, item) => sum + item.file.size, 0);
  const canStart = files.length > 0 && !invalid.length && !Object.keys(rowErrors).length && !videoNeedsInterval;

  const add = (incoming: File[]) => {
    if (!incoming.length) return;
    const outcome = addFiles(files, incoming, formatBytes, () => crypto.randomUUID());
    setFiles(outcome.files);
    if (outcome.skipped) toast.show({ tone: "info", title: `${plural(outcome.skipped, "file")} already in the list` });
    if (outcome.overLimit) toast.show({ tone: "warning", title: `Up to ${MAX_FILES} files per batch`, description: `${plural(outcome.overLimit, "file")} were not added.` });
    if (inputRef.current) inputRef.current.value = "";
  };

  const onDrop = (event: DragEvent) => {
    event.preventDefault();
    setDragging(false);
    add(Array.from(event.dataTransfer.files ?? []));
  };

  const start = async () => {
    if (!canStart) return;
    const metadata = rowsToMetadata(rows);
    const batch = files.map((item) => ({ item, options: optionsFor(item, profiles, processing, metadata) }));
    setFiles([]); // the form is ready for the next batch at once; transfers continue in the background
    setWaiting(batch.map(({ item }) => item));
    await runBatch(
      batch,
      async ({ item, options }) => {
        setWaiting((current) => current.filter((pending) => pending.key !== item.key));
        await uploads.start(item.file, options);
      },
      { concurrency: FILE_CONCURRENCY },
    );
  };

  const steps = useMemo(() => {
    const list = ["Upload in parts straight to storage", "Check each stored size, then register the assets"];
    if (groups.video.count) {
      if (profiles.video === "standard") {
        list.push(`Videos: ${clipModeLabel(processing.clipMode).toLowerCase()}, ${processing.frameMode === "none" ? "no frames" : frameModeLabel(processing.frameMode, processing.frameInterval).toLowerCase()}, thumbnail`);
      } else if (profiles.video === "thumbnail_only") list.push("Videos: a thumbnail each");
      else list.push("Videos: stored as uploaded");
    }
    if (groups.image.count) list.push(profiles.image === "upload_only" ? "Images: stored as uploaded" : "Images: a thumbnail each");
    if (groups.other.count) list.push("Other files: stored as uploaded");
    if (kinds.some((kind) => profiles[kind] !== "upload_only")) list.push("Link every output in the lineage graph");
    return list;
  }, [groups.image.count, groups.other.count, groups.video.count, kinds, processing, profiles]);

  const jobs = uploads.jobs;
  const running = jobs.filter((job) => isActive(job) || job.phase === "paused");

  return (
    <>
      <PageHeader
        title="Upload media"
        description="Up to 50 files at a time, each up to 10 GiB. Uploads keep running while you use the rest of the console."
        info="Files are split into parts and sent straight to object storage in parallel. If the connection drops, completed parts are kept and the upload resumes where it stopped, even after a page reload."
      />

      <div className="upload-layout">
        <div className="stack stack--lg">
          <Card title="Choose files" step={1} icon={CloudUpload} subtitle={files.length ? `${plural(files.length, "file")} · ${formatBytes(totalBytes)}` : undefined}>
            <div className="stack">
              <label
                className="dropzone"
                data-dragging={dragging}
                data-compact={files.length > 0 || undefined}
                onDragOver={(event) => {
                  event.preventDefault();
                  setDragging(true);
                }}
                onDragLeave={() => setDragging(false)}
                onDrop={onDrop}
              >
                <input ref={inputRef} type="file" multiple className="sr-only" onChange={(event) => add(Array.from(event.target.files ?? []))} />
                <span className="dropzone__icon" aria-hidden><Upload size={24} /></span>
                <strong>{files.length ? "Add more files" : <>Drop files here, or <span className="link">browse</span></>}</strong>
                <span className="muted text-sm">Videos, images or any other file · up to {formatBytes(MAX_BYTES)} each</span>
              </label>
              {files.length > 0 && (
                <ul className="file-list" aria-label="Files to upload">
                  {files.map((item) => {
                    const Icon = KIND_ICON[item.kind];
                    return (
                      <li key={item.key} className="file-card" data-invalid={Boolean(item.error)}>
                        <span className="file-card__icon" aria-hidden><Icon size={20} /></span>
                        <span className="file-card__body">
                          <strong className="truncate" title={item.file.name}>{item.file.name}</strong>
                          <span className="muted text-sm num">{formatBytes(item.file.size)} · {item.file.type || "Unknown type"}</span>
                          {item.error && <span className="field__error">{item.error}</span>}
                        </span>
                        <Select
                          aria-label={`Asset type for ${item.file.name}`}
                          value={item.assetType}
                          onChange={(assetType) => setFiles((current) => current.map((entry) => (entry.key === item.key ? { ...entry, assetType } : entry)))}
                          options={ASSET_TYPES}
                        />
                        <IconButton icon={X} label={`Remove ${item.file.name}`} onClick={() => setFiles((current) => current.filter((entry) => entry.key !== item.key))} />
                      </li>
                    );
                  })}
                </ul>
              )}
              {invalid.length > 0 && <Alert tone="danger">Remove {plural(invalid.length, "file")} that cannot be uploaded before starting.</Alert>}
              <div className="disclosure">
                <button
                  type="button"
                  className="disclosure__toggle"
                  aria-expanded={tagsShown}
                  aria-controls={tagsPanelId}
                  onClick={() => setTagsOpen((open) => !open)}
                >
                  <Tags size={16} aria-hidden />
                  <span>Add tags to this batch</span>
                  <span className="muted text-sm">{filledTags ? `${plural(filledTags, "tag")} set` : "Optional"}</span>
                  <ChevronDown size={16} aria-hidden className="disclosure__chevron" />
                </button>
                <div id={tagsPanelId} className="disclosure__panel" hidden={!tagsShown}>
                  <p className="muted text-sm">
                    Every file in this batch gets these tags, for example <b>robot</b> = <b>arm-01</b>. In Assets, filter exactly by typing <b>robot:arm-01</b>.
                    Empty tags are skipped. You can also edit an asset's tags later from its details.
                  </p>
                  <MetadataEditor rows={rows} onChange={setRows} />
                </div>
              </div>
            </div>
          </Card>

          <Card title="Processing" step={2} icon={Sparkles} subtitle="What to create from each kind of file after it uploads.">
            {!kinds.length ? (
              <p className="muted">Choose files first: the options adapt to what you add (videos, images or other files).</p>
            ) : (
              <div className="stack stack--lg">
                {kinds.map((kind) => {
                  const Icon = KIND_ICON[kind];
                  return (
                    <section key={kind} className="profile-group" aria-labelledby={`profile-${kind}`}>
                      <h3 className="profile-group__title" id={`profile-${kind}`}>
                        <Icon size={16} aria-hidden /> {KIND_LABEL[kind]} <Badge>{groups[kind].count}</Badge>
                        <span className="muted text-sm num">{formatBytes(groups[kind].bytes)}</span>
                      </h3>
                      <ChoiceGroup
                        name={`profile-${kind}`}
                        label={`Processing for ${KIND_LABEL[kind].toLowerCase()}`}
                        value={profilesFor(kind).includes(profiles[kind]) ? profiles[kind] : "upload_only"}
                        onChange={(value) => setProfiles((current) => ({ ...current, [kind]: value }))}
                        minWidth={168}
                        options={PROFILE_CHOICES[kind]}
                      />
                      {kind === "video" && profiles.video === "standard" && <ProcessingOptions value={processing} onChange={setProcessing} />}
                    </section>
                  );
                })}
              </div>
            )}
          </Card>
        </div>

        <div className="upload-aside">
          <Card title="Summary" icon={CheckCircle2}>
            <div className="stack">
              {files.length ? (
                <>
                  <p className="num" style={{ margin: 0 }}><strong>{plural(files.length, "file")}</strong> · {formatBytes(totalBytes)}</p>
                  <ol className="steps">
                    {steps.map((step) => (
                      <li key={step}>
                        <CheckCircle2 size={16} aria-hidden />
                        <span>{step}</span>
                      </li>
                    ))}
                  </ol>
                </>
              ) : (
                <p className="muted">Choose files to see what will happen.</p>
              )}
              <Button variant="primary" size="lg" block icon={Upload} onClick={() => void start()} disabled={!canStart}>
                {files.length > 1 ? `Upload ${files.length} files` : "Start upload"}
              </Button>
              {files.length > 0 && Object.keys(rowErrors).length > 0 && <p className="field__error">Fix the highlighted tags under “Add tags to this batch” first.</p>}
              {videoNeedsInterval && <p className="field__error">Fix the frame interval first.</p>}
            </div>
          </Card>
        </div>
      </div>

      <Card
        title="Uploads"
        icon={History}
        flush
        subtitle={running.length || waiting.length ? `${running.length} in progress${waiting.length ? ` · ${waiting.length} waiting` : ""}` : undefined}
        info="Only uploads started in this browser are listed. Close or reload the tab and unfinished uploads are offered for resumption below."
      >
        {!jobs.length && !waiting.length && !uploads.recoverable.length ? (
          <EmptyState icon={CloudUpload} title="Nothing uploaded in this session">Uploads you start appear here with live progress, speed and time remaining.</EmptyState>
        ) : (
          <div>
            {jobs.map((job) => <UploadJobRow key={job.key} job={job} onOpenPipeline={(id) => navigate({ page: "pipelines", id })} onOpenAsset={(id) => navigate({ page: "assets", id })} />)}
            {waiting.map((item) => (
              <div className="job-row" key={item.key}>
                <span className="job-row__icon" aria-hidden><History size={18} /></span>
                <span className="job-row__main">
                  <span className="row" style={{ gap: 8 }}>
                    <strong className="truncate" title={item.file.name}>{item.file.name}</strong>
                    <StatusBadge status="queued" label="Waiting" />
                  </span>
                  <span className="muted text-sm num">{formatBytes(item.file.size)} · starts when a transfer slot frees up</span>
                </span>
              </div>
            ))}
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
  const { pause, resume, restart, cancel, dismiss } = useUploads();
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
        {(job.phase === "paused" || job.phase === "failed") && job.uploadId && !job.closed && <Button size="sm" variant="primary" icon={Play} onClick={() => void resume(job.key)}>Resume</Button>}
        {job.closed && <Button size="sm" variant="primary" icon={RefreshCw} onClick={() => void restart(job.key)}>Start again</Button>}
        {job.phase === "processing" && job.executionId && <Button size="sm" onClick={() => onOpenPipeline(job.executionId!)}>Watch processing</Button>}
        {job.phase === "completed" && job.assetId && <Button size="sm" onClick={() => onOpenAsset(job.assetId!)}>Open asset</Button>}
        {(active || job.phase === "paused" || (job.phase === "failed" && !job.closed)) && <IconButton icon={X} label="Cancel upload" size="sm" onClick={() => void cancel(job.key)} />}
        {job.closed && <IconButton icon={CheckCircle2} label="Clear from list" size="sm" onClick={() => dismiss(job.key)} />}
        {!active && job.phase !== "paused" && job.phase !== "failed" && <IconButton icon={CheckCircle2} label="Clear from list" size="sm" onClick={() => dismiss(job.key)} />}
      </span>
    </div>
  );
}
