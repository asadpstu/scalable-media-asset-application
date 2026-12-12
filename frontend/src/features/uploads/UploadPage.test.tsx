// @vitest-environment jsdom
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { mockApi, renderWithProviders, USER, type Api } from "@/test/harness";
import { UploadManagerProvider } from "./UploadManager";
import { UploadPage } from "./UploadPage";

let api: Api;

function renderPage() {
  return renderWithProviders(
    <UploadManagerProvider token="t" onOpenPipeline={() => undefined} onOpenAsset={() => undefined}>
      <UploadPage token="t" user={USER} navigate={vi.fn()} />
    </UploadManagerProvider>,
  );
}

const video = () => new File([new Uint8Array(64)], "run-01.mp4", { type: "video/mp4", lastModified: 1 });
const image = () => new File([new Uint8Array(32)], "frame.png", { type: "image/png", lastModified: 2 });
const archive = () => new File([new Uint8Array(16)], "labels.zip", { type: "application/zip", lastModified: 3 });
const fileInput = () => document.querySelector<HTMLInputElement>('input[type="file"]')!;

beforeEach(() => {
  api = mockApi();
  // stop each upload right after "create": these tests check what is requested, not the transfer
  api.on("POST", "/api/v1/uploads", { status: 422, body: { title: "Rejected in test", detail: "stopped by the test", code: "test_stop" } });
});

describe("guided multi-file upload", () => {
  it("adapts the processing options to the kinds of files chosen", async () => {
    const user = userEvent.setup();
    renderPage();
    expect(screen.getByText(/the options adapt to what you add/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Start upload" })).toBeDisabled();

    await user.upload(fileInput(), [video(), image(), archive()]);
    const list = screen.getByRole("list", { name: "Files to upload" });
    expect(within(list).getAllByRole("listitem")).toHaveLength(3);
    expect(screen.getByRole("radiogroup", { name: "Processing for videos" })).toBeInTheDocument();
    expect(within(screen.getByRole("radiogroup", { name: "Processing for images" })).getAllByRole("radio")).toHaveLength(2);
    expect(within(screen.getByRole("radiogroup", { name: "Processing for other files" })).getAllByRole("radio")).toHaveLength(1);
    expect(screen.getByRole("button", { name: "Upload 3 files" })).toBeEnabled();

    await user.click(within(list).getByRole("button", { name: "Remove run-01.mp4" }));
    expect(screen.queryByRole("radiogroup", { name: "Processing for videos" })).not.toBeInTheDocument();
  });

  it("refuses empty files and skips duplicates", async () => {
    const user = userEvent.setup();
    renderPage();
    await user.upload(fileInput(), [new File([], "empty.mp4", { type: "video/mp4" })]);
    expect(screen.getByText("This file is empty.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Start upload" })).toBeDisabled();
    await user.upload(fileInput(), [image()]);
    await user.upload(fileInput(), [image()]);
    expect(await screen.findByText("1 file already in the list")).toBeInTheDocument();
    expect(within(screen.getByRole("list", { name: "Files to upload" })).getAllByRole("listitem")).toHaveLength(2);
  });

  it("keeps batch tags collapsed until asked for, and never hides a tag that blocks the upload", async () => {
    const user = userEvent.setup();
    renderPage();
    await user.upload(fileInput(), [image()]);
    const toggle = screen.getByRole("button", { name: /Add tags to this batch/ });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(toggle).toHaveTextContent("Optional");
    expect(screen.queryByRole("textbox", { name: "Metadata value 1" })).not.toBeInTheDocument();

    await user.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    await user.type(screen.getByRole("textbox", { name: "Metadata value 1" }), "arm-01");
    expect(toggle).toHaveTextContent("1 tag set");
    await user.click(toggle);
    expect(toggle).toHaveTextContent("1 tag set"); // still summarised while collapsed

    // a value without a name blocks the upload, so the panel stays visible even when toggled closed
    await user.click(toggle);
    await user.clear(screen.getByRole("textbox", { name: "Metadata name 1" }));
    await user.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("textbox", { name: "Metadata value 1" })).toBeVisible();
    expect(screen.getByRole("button", { name: "Start upload" })).toBeDisabled();
  });

  it("sends each file with the options of its kind and the shared tags", async () => {
    const user = userEvent.setup();
    renderPage();
    await user.upload(fileInput(), [video(), image(), archive()]);
    await user.click(within(screen.getByRole("radiogroup", { name: "Processing for images" })).getByRole("radio", { name: /Store only/ }));
    await user.click(screen.getByRole("button", { name: /Add tags to this batch/ }));
    await user.type(screen.getByRole("textbox", { name: "Metadata value 1" }), "arm-01"); // robot = arm-01
    await user.click(screen.getByRole("button", { name: "Upload 3 files" }));
    await waitFor(() => expect(api.callsTo("POST", "/api/v1/uploads")).toHaveLength(3));
    const bodies = Object.fromEntries(api.callsTo("POST", "/api/v1/uploads").map((call) => {
      const body = call.body as Record<string, unknown>;
      return [body.filename, body];
    }));
    expect(bodies["run-01.mp4"]).toMatchObject({
      asset_type: "raw_video", processing_profile: "standard", processed_clip_mode: "preview_30s", metadata: { robot: "arm-01" },
    });
    expect(bodies["frame.png"]).toMatchObject({ asset_type: "annotated_image", processing_profile: "upload_only", processed_clip_mode: "none", frame_extraction_mode: "none" });
    expect(bodies["labels.zip"]).toMatchObject({ asset_type: "dataset_export", processing_profile: "upload_only" });
    // the form resets at once; each rejected start is reported, not swallowed
    expect(screen.queryByRole("list", { name: "Files to upload" })).not.toBeInTheDocument();
    expect(await screen.findAllByText("stopped by the test")).not.toHaveLength(0);
  });
});
