/** Human names for pipeline stages, in execution order. */
export const STAGES: ReadonlyArray<{ id: string; label: string; description: string }> = [
  { id: "verification", label: "Verify", description: "Check the stored file's size and checksum." },
  { id: "metadata_extraction", label: "Inspect", description: "Read duration, resolution and codec." },
  { id: "processed_clip", label: "Clip", description: "Create the web-friendly video copy." },
  { id: "frame_extraction", label: "Frames", description: "Extract still images from the video." },
  { id: "derived_images", label: "Images", description: "Create thumbnails and resized images." },
  { id: "visualization", label: "Visualize", description: "Render summary visualisations." },
  { id: "search_indexing", label: "Index", description: "Make the new assets searchable." },
  { id: "finalization", label: "Finish", description: "Link outputs in the lineage graph." },
];

export function stageLabel(stage: string | null | undefined): string {
  if (!stage) return "Waiting for a worker";
  return STAGES.find((item) => item.id === stage)?.label ?? stage.replaceAll("_", " ");
}

export const ACTIVE_STATUSES = new Set(["queued", "running", "retrying"]);
export const RETRYABLE_STATUSES = new Set(["failed", "dead_lettered", "cancelled"]);
