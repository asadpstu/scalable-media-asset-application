import { describe, expect, it } from "vitest";
import { addFiles, groupCounts, kindOf, MAX_FILES, optionsFor, profilesFor, type PlannedFile } from "./uploadPlan";

const bytes = (n: number) => `${n} B`;
let counter = 0;
const key = () => `k${++counter}`;
const file = (name: string, type: string, size = 10, lastModified = 1) => ({ name, type, size, lastModified }) as File;

describe("upload plan", () => {
  it("detects the kind and a sensible asset type per file", () => {
    const { files } = addFiles([], [file("a.mp4", "video/mp4"), file("b.png", "image/png"), file("c.zip", "application/zip")], bytes, key);
    expect(files.map((f) => [f.kind, f.assetType])).toEqual([
      ["video", "raw_video"],
      ["image", "annotated_image"],
      ["other", "dataset_export"],
    ]);
    expect(kindOf({ type: "" })).toBe("other");
  });

  it("flags empty and oversized files and skips exact duplicates", () => {
    const first = addFiles([], [file("empty.mp4", "video/mp4", 0), file("huge.mp4", "video/mp4", 11 * 1024 ** 3)], bytes, key);
    expect(first.files.map((f) => Boolean(f.error))).toEqual([true, true]);
    const again = addFiles(first.files, [file("empty.mp4", "video/mp4", 0)], bytes, key);
    expect(again.skipped).toBe(1);
    expect(again.files).toHaveLength(2);
  });

  it("caps a batch at MAX_FILES", () => {
    const many = Array.from({ length: MAX_FILES + 3 }, (_, i) => file(`f${i}.bin`, "", 1, i));
    const outcome = addFiles([], many, bytes, key);
    expect(outcome.files).toHaveLength(MAX_FILES);
    expect(outcome.overLimit).toBe(3);
  });

  it("only offers processing for media", () => {
    expect(profilesFor("other")).toEqual(["upload_only"]);
    expect(profilesFor("video")).toContain("standard");
  });

  it("sends video options only for fully processed videos", () => {
    const { files } = addFiles([], [file("a.mp4", "video/mp4"), file("b.png", "image/png"), file("c.csv", "text/csv")], bytes, key);
    const [video, image, other] = files as [PlannedFile, PlannedFile, PlannedFile];
    const processing = { clipMode: "preview_30s", frameMode: "custom_interval", frameInterval: 2 } as const;
    const profiles = { video: "standard", image: "standard", other: "standard" } as const;
    expect(optionsFor(video, profiles, processing, { robot: "arm" })).toMatchObject({
      profile: "standard", clipMode: "preview_30s", frameMode: "custom_interval", frameInterval: 2, metadata: { robot: "arm" },
    });
    expect(optionsFor(image, profiles, processing, {})).toMatchObject({ profile: "standard", clipMode: "none", frameMode: "none", frameInterval: null });
    expect(optionsFor(other, profiles, processing, {})).toMatchObject({ profile: "upload_only", clipMode: "none" });
    expect(groupCounts(files)).toEqual({ video: { count: 1, bytes: 10 }, image: { count: 1, bytes: 10 }, other: { count: 1, bytes: 10 } });
  });
});
