import type { FrameExtractionMode, ProcessedClipMode } from "./model";

export function clipModeLabel(mode: ProcessedClipMode): string {
  return ({
    preview_3s: "3-second preview",
    preview_30s: "30-second preview",
    full: "Full-duration optimized copy",
    none: "No processed clip",
  } as Record<ProcessedClipMode, string>)[mode] ?? mode;
}

export function frameModeLabel(mode: FrameExtractionMode, interval?: number | null): string {
  return ({
    representative: "3 representative frames",
    every_second: "1 frame every second",
    custom_interval: `1 frame every ${interval ?? "?"} seconds`,
    every_frame: "Every source frame",
    none: "No frame extraction",
  } as Record<FrameExtractionMode, string>)[mode] ?? mode;
}
