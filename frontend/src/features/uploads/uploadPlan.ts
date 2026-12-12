/** Pure planning logic for the guided multi-file upload (unit-tested; no React). */
import type { ProcessedClipMode, FrameExtractionMode } from "@/entities";
import type { ProcessingProfile, UploadOptions } from "./UploadManager";

export const MAX_BYTES = 10 * 1024 ** 3;
export const MAX_FILES = 50;

export type FileKind = "video" | "image" | "other";

export interface PlannedFile {
  key: string;
  file: File;
  kind: FileKind;
  assetType: string;
  error: string | null;
}

export interface VideoProcessing {
  clipMode: ProcessedClipMode;
  frameMode: FrameExtractionMode;
  frameInterval: number;
}

export function kindOf(file: Pick<File, "type">): FileKind {
  if (file.type.startsWith("video/")) return "video";
  if (file.type.startsWith("image/")) return "image";
  return "other";
}

export function defaultAssetType(kind: FileKind): string {
  return kind === "video" ? "raw_video" : kind === "image" ? "annotated_image" : "dataset_export";
}

export function fileError(file: Pick<File, "size">, formatBytes: (n: number) => string): string | null {
  if (file.size === 0) return "This file is empty.";
  if (file.size > MAX_BYTES) return `Files can be up to ${formatBytes(MAX_BYTES)}; this one is ${formatBytes(file.size)}.`;
  return null;
}

/** Profiles each kind of file supports: anything can be stored; only media is processed. */
export function profilesFor(kind: FileKind): ProcessingProfile[] {
  return kind === "other" ? ["upload_only"] : ["standard", "thumbnail_only", "upload_only"];
}

/** Add files to the plan; exact duplicates (same name, size and modification time) are skipped. */
export function addFiles(
  current: PlannedFile[],
  incoming: File[],
  formatBytes: (n: number) => string,
  makeKey: () => string,
): { files: PlannedFile[]; skipped: number; overLimit: number } {
  const seen = new Set(current.map(({ file }) => `${file.name}:${file.size}:${file.lastModified}`));
  const next = [...current];
  let skipped = 0;
  let overLimit = 0;
  for (const file of incoming) {
    const id = `${file.name}:${file.size}:${file.lastModified}`;
    if (seen.has(id)) {
      skipped++;
      continue;
    }
    if (next.length >= MAX_FILES) {
      overLimit++;
      continue;
    }
    seen.add(id);
    const kind = kindOf(file);
    next.push({ key: makeKey(), file, kind, assetType: defaultAssetType(kind), error: fileError(file, formatBytes) });
  }
  return { files: next, skipped, overLimit };
}

export function groupCounts(files: PlannedFile[]): Record<FileKind, { count: number; bytes: number }> {
  const groups: Record<FileKind, { count: number; bytes: number }> = {
    video: { count: 0, bytes: 0 },
    image: { count: 0, bytes: 0 },
    other: { count: 0, bytes: 0 },
  };
  for (const { kind, file } of files) {
    groups[kind].count++;
    groups[kind].bytes += file.size;
  }
  return groups;
}

/** The exact options sent for one file: options that do not apply to its kind are switched off. */
export function optionsFor(
  planned: PlannedFile,
  profiles: Record<FileKind, ProcessingProfile>,
  video: VideoProcessing,
  metadata: Record<string, unknown>,
): UploadOptions {
  const allowed = profilesFor(planned.kind);
  const profile = allowed.includes(profiles[planned.kind]) ? profiles[planned.kind] : "upload_only";
  const fullVideo = planned.kind === "video" && profile === "standard";
  return {
    assetType: planned.assetType,
    metadata,
    profile,
    clipMode: fullVideo ? video.clipMode : "none",
    frameMode: fullVideo ? video.frameMode : "none",
    frameInterval: fullVideo && video.frameMode === "custom_interval" ? video.frameInterval : null,
  };
}
