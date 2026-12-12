// @vitest-environment jsdom
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { PipelineEventsProvider } from "@/entities/pipeline/PipelineEvents";
import type { Asset } from "@/entities";
import { asset, mockApi, renderWithProviders, searchResponse, USER, type Api } from "@/test/harness";
import { AssetsPage } from "./AssetsPage";

let api: Api;
const navigate = vi.fn();

function renderPage(routeId?: string) {
  return renderWithProviders(
    <PipelineEventsProvider token="t" onOpen={() => undefined}>
      <AssetsPage token="t" user={USER} routeId={routeId} navigate={navigate} />
    </PipelineEventsProvider>,
  );
}

const lastSearch = () => api.callsTo("POST", "/api/v1/assets/search").at(-1)?.body as Record<string, unknown>;

async function choose(user: ReturnType<typeof userEvent.setup>, label: string, option: RegExp) {
  await user.click(screen.getByRole("combobox", { name: label }));
  await user.click(await screen.findByRole("option", { name: option }));
}

let items: Asset[];
beforeEach(() => {
  navigate.mockReset();
  api = mockApi();
  items = [asset({ filename: "arm-01.mp4" }), asset({ filename: "gripper.png", asset_type: "annotated_image", media_type: "image/png", status: "failed" })];
  api.on("POST", "/api/v1/assets/search", () => ({
    body: searchResponse(items, { facets: { asset_type: { raw_video: 1, annotated_image: 1 }, status: { available: 1, failed: 1 } } }),
  }));
});

describe("asset browser", () => {
  it("lists assets with an accurate result count", async () => {
    renderPage();
    expect(await screen.findByText("arm-01.mp4")).toBeInTheDocument();
    expect(screen.getByText(/Showing/)).toHaveTextContent("Showing 2 of 2 assets");
    expect(lastSearch()).toMatchObject({ sort: "newest", include_total: true, statuses: [], asset_types: [] });
  });

  it("filters by status and sorts, sending exactly that to the API", async () => {
    const user = userEvent.setup();
    renderPage();
    await screen.findByText("arm-01.mp4");
    await choose(user, "Filter by status", /^Failed/);
    await waitFor(() => expect(lastSearch()).toMatchObject({ statuses: ["failed"] }));
    expect(screen.getByRole("button", { name: "Remove filter Status: Failed" })).toBeInTheDocument();
    await choose(user, "Sort by", /Largest first/);
    await waitFor(() => expect(lastSearch()).toMatchObject({ statuses: ["failed"], sort: "largest" }));
    await user.click(screen.getByRole("button", { name: "Clear all" }));
    await waitFor(() => expect(lastSearch()).toMatchObject({ statuses: [] }));
  });

  it("debounces typing into one request with the parsed metadata filter", async () => {
    const user = userEvent.setup();
    renderPage();
    await screen.findByText("arm-01.mp4");
    const before = api.callsTo("POST", "/api/v1/assets/search").length;
    await user.type(screen.getByRole("textbox", { name: "Search assets" }), "robot:arm-01 pick");
    await waitFor(() => expect(lastSearch()).toMatchObject({ query: "pick", metadata: { robot: "arm-01" } }));
    expect(api.callsTo("POST", "/api/v1/assets/search").length - before).toBeLessThanOrEqual(2);
  });

  it("shows the empty state, and a different one when filters hide everything", async () => {
    items = [];
    const user = userEvent.setup();
    renderPage();
    expect(await screen.findByText("No assets yet")).toBeInTheDocument();
    const uploadButtons = screen.getAllByRole("button", { name: "Upload media" }); // header + empty state
    expect(uploadButtons).toHaveLength(2);
    await user.click(uploadButtons[1]);
    expect(navigate).toHaveBeenCalledWith({ page: "upload" });
    await user.type(screen.getByRole("textbox", { name: "Search assets" }), "zzz");
    expect(await screen.findByText("No assets match these filters")).toBeInTheDocument();
  });

  it("shows an error with a working retry", async () => {
    let fail = true;
    api.on("POST", "/api/v1/assets/search", () =>
      fail ? { status: 500, body: { title: "Internal error", detail: "Search is unavailable", code: "internal" } } : { body: searchResponse(items) },
    );
    const user = userEvent.setup();
    renderPage();
    expect(await screen.findByText("Could not load assets")).toBeInTheDocument();
    fail = false;
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("arm-01.mp4")).toBeInTheDocument();
    expect(screen.queryByText("Could not load assets")).not.toBeInTheDocument();
  });

  it("selects assets for bulk actions and confirms a bulk delete", async () => {
    api.on("DELETE", /\/api\/v1\/assets\/.+/, { status: 204 });
    const user = userEvent.setup();
    renderPage();
    await screen.findByText("arm-01.mp4");
    await user.click(screen.getByRole("checkbox", { name: "Select arm-01.mp4" }));
    const bar = screen.getByRole("region", { name: "Bulk actions" });
    expect(within(bar).getByText("1")).toBeInTheDocument();
    await user.click(screen.getByRole("checkbox", { name: "Select gripper.png" }));
    await user.click(within(bar).getByRole("button", { name: "Delete" }));
    const dialog = await screen.findByRole("dialog", { name: "Delete 2 assets?" });
    await user.keyboard("{Escape}");
    expect(dialog).not.toBeInTheDocument();
    expect(api.callsTo("DELETE", /\/api\/v1\/assets\//)).toHaveLength(0);

    await user.click(within(bar).getByRole("button", { name: "Delete" }));
    await user.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Delete 2 assets" }));
    await waitFor(() => expect(api.callsTo("DELETE", /\/api\/v1\/assets\//)).toHaveLength(2));
    await waitFor(() => expect(screen.queryByText("arm-01.mp4")).not.toBeInTheDocument());
    expect(screen.queryByRole("region", { name: "Bulk actions" })).not.toBeInTheDocument();
  });

  it("keeps failed bulk items selected and says why", async () => {
    api.on("POST", "/api/v1/pipeline-executions", (call) =>
      (call.body as { source_asset_id: string }).source_asset_id === items[0].id
        ? { status: 201, body: { id: "run-1", status: "queued" } }
        : { status: 429, body: { title: "Too many runs", detail: "Concurrent processing limit reached", code: "active_pipeline_limit" } },
    );
    const user = userEvent.setup();
    renderPage();
    await screen.findByText("arm-01.mp4");
    await user.click(screen.getByRole("checkbox", { name: "Select arm-01.mp4" }));
    await user.click(screen.getByRole("checkbox", { name: "Select gripper.png" }));
    await user.click(screen.getByRole("button", { name: /^Process/ }));
    await user.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Start processing" }));
    expect(await screen.findByText("Processing started for 1 asset")).toBeInTheDocument();
    expect(screen.getByText(/Concurrent processing limit reached/)).toBeInTheDocument();
    expect(screen.getByRole("checkbox", { name: "Select gripper.png" })).toBeChecked();
    expect(screen.getByRole("checkbox", { name: "Select arm-01.mp4" })).not.toBeChecked();
  });
});
