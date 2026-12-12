/** Processing settings shared by the upload wizard and asset reprocessing. */
import type { FrameExtractionMode, ProcessedClipMode } from "@/entities";
import { clipModeLabel, frameModeLabel } from "@/entities/pipeline/mediaModes";
import { Field, Input, Select, type SelectOption } from "@/shared/ui";

export interface ProcessingSettings {
  clipMode: ProcessedClipMode;
  frameMode: FrameExtractionMode;
  frameInterval: number;
}

export const DEFAULT_PROCESSING: ProcessingSettings = { clipMode: "preview_30s", frameMode: "representative", frameInterval: 5 };

const CLIP_DESCRIPTIONS: Record<ProcessedClipMode, string> = {
  preview_3s: "Fastest. A short loop for quick review.",
  preview_30s: "Recommended. Enough to judge the recording.",
  full: "Re-encodes the whole video. Slowest.",
  none: "Keep only the original file.",
};

const FRAME_DESCRIPTIONS: Record<FrameExtractionMode, string> = {
  representative: "Start, middle and end. Recommended.",
  every_second: "Good for scrubbing through a recording.",
  custom_interval: "Choose the spacing yourself.",
  every_frame: "Thousands of images. Counts against your quota.",
  none: "Do not extract still images.",
};

const CLIP_OPTIONS: SelectOption[] = (Object.keys(CLIP_DESCRIPTIONS) as ProcessedClipMode[]).map((mode) => ({
  value: mode,
  label: clipModeLabel(mode),
  description: CLIP_DESCRIPTIONS[mode],
}));

const FRAME_OPTIONS: SelectOption[] = (Object.keys(FRAME_DESCRIPTIONS) as FrameExtractionMode[]).map((mode) => ({
  value: mode,
  label: mode === "custom_interval" ? "Custom interval" : frameModeLabel(mode),
  description: FRAME_DESCRIPTIONS[mode],
}));

export const MIN_INTERVAL = 0.1;
export const MAX_INTERVAL = 3600;

export function intervalError(settings: ProcessingSettings): string | null {
  if (settings.frameMode !== "custom_interval") return null;
  const value = settings.frameInterval;
  if (!Number.isFinite(value) || value < MIN_INTERVAL || value > MAX_INTERVAL) return `Enter a value from ${MIN_INTERVAL} to ${MAX_INTERVAL} seconds.`;
  return null;
}

export function ProcessingOptions({ value, onChange }: { value: ProcessingSettings; onChange: (value: ProcessingSettings) => void }) {
  const error = intervalError(value);
  return (
    <div className="form-grid">
      <Field label="Processed clip" info="A web-friendly copy of the video that plays in any browser.">
        {({ id }) => (
          <Select
            id={id}
            value={value.clipMode}
            onChange={(next) => onChange({ ...value, clipMode: next as ProcessedClipMode })}
            options={CLIP_OPTIONS}
          />
        )}
      </Field>
      <Field label="Frame extraction" info="Still images taken from the video. Each one becomes its own asset, linked to the video in the lineage graph.">
        {({ id }) => (
          <Select
            id={id}
            value={value.frameMode}
            onChange={(next) => onChange({ ...value, frameMode: next as FrameExtractionMode })}
            options={FRAME_OPTIONS}
          />
        )}
      </Field>
      {value.frameMode === "custom_interval" && (
        <Field label="Interval" error={error} hint={`One frame every N seconds (${MIN_INTERVAL}–${MAX_INTERVAL}).`}>
          {({ id, describedBy, invalid }) => (
            <Input
              id={id}
              aria-describedby={describedBy}
              invalid={invalid}
              type="number"
              inputMode="decimal"
              min={MIN_INTERVAL}
              max={MAX_INTERVAL}
              step={0.1}
              value={Number.isFinite(value.frameInterval) ? value.frameInterval : ""}
              onChange={(event) => onChange({ ...value, frameInterval: event.target.value === "" ? Number.NaN : Number(event.target.value) })}
              suffix="seconds"
            />
          )}
        </Field>
      )}
    </div>
  );
}
