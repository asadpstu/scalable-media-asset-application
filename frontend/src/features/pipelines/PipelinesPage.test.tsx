// @vitest-environment jsdom
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { PipelineExecution } from "@/entities";
import { PipelineEventsProvider } from "@/entities/pipeline/PipelineEvents";
import { mockApi, renderWithProviders, USER, type Api } from "@/test/harness";
import { PipelinesPage } from "./PipelinesPage";

let api: Api;
const navigate = vi.fn();

const run = (id: string, overrides: Partial<PipelineExecution> = {}): PipelineExecution => ({
  id,
  name: `Process ${id}.mp4`,
  pipeline_type: "standard_media_ingestion",
  status: "running",
  current_stage: "extract_frames",
  progress: 40,
  cancel_requested: false,
  parameters: {},
  result_summary: {},
  created_at: "2026-12-12T08:00:00Z",
  ...overrides,
});

let runs: PipelineExecution[];
let detailStatus = "running";

function renderPage(routeId?: string) {
  return renderWithProviders(
    <PipelineEventsProvider token="t" onOpen={() => undefined}>
      <PipelinesPage token="t" user={USER} routeId={routeId} navigate={navigate} />
    </PipelineEventsProvider>,
  );
}

beforeEach(() => {
  navigate.mockReset();
  detailStatus = "running";
  api = mockApi();
  runs = [run("r1"), run("r2", { status: "failed", error_message: "Corrupt input", progress: 100 })];
  api.on("GET", /\/api\/v1\/pipeline-executions\?/, (call) => {
    const status = new URL(call.path, "http://x").searchParams.get("status");
    return { body: status ? runs.filter((item) => item.status === status) : runs };
  });
  api.on("GET", "/api/v1/pipeline-statistics", {
    body: { running: 1, queued: 0, completed: 0, failed: 1, cancelled: 0, dead_lettered: 0, events_last_hour: 4, worker_concurrency: 4, throughput_last_hour: 0, average_duration_seconds: 0 },
  });
  api.on("GET", "/api/v1/pipeline-executions/r1", () => ({
    body: {
      execution: run("r1", { status: detailStatus, progress: detailStatus === "completed" ? 100 : 40 }),
      jobs: [{ id: "j1", stage: "extract_frames", status: detailStatus === "completed" ? "completed" : "running", progress: 40, retry_count: 0, input_summary: {}, output_summary: {}, metrics: {}, created_at: "2026-12-12T08:00:00Z" }],
      derived_assets: [],
    },
  }));
});

describe("processing center", () => {
  it("lists runs with live counts and filters by status", async () => {
    const user = userEvent.setup();
    renderPage();
    const list = await screen.findByRole("list", { name: "Processing runs" });
    expect(within(list).getAllByRole("button")).toHaveLength(2);
    expect(screen.getByText("4 worker slots")).toBeInTheDocument();
    await user.click(screen.getByRole("combobox", { name: "Filter runs by status" }));
    await user.click(await screen.findByRole("option", { name: /^Failed/ }));
    await waitFor(() => expect(within(screen.getByRole("list", { name: "Processing runs" })).getAllByRole("button")).toHaveLength(1));
    expect(api.callsTo("GET", /status=failed/)).toHaveLength(1);
    expect(screen.getByText("Select a run")).toBeInTheDocument();
  });

  it("opens a run in the detail pane", async () => {
    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByRole("button", { name: /Process r2\.mp4/ }));
    expect(navigate).toHaveBeenCalledWith({ page: "pipelines", id: "r2" });
  });

  it("refreshes the selected run when its live events arrive", async () => {
    renderPage("r1");
    expect(await screen.findAllByText("Process r1.mp4")).not.toHaveLength(0);
    const before = api.callsTo("GET", "/api/v1/pipeline-executions/r1").length;
    detailStatus = "completed";
    api.emit([{ id: 101, execution_id: "r1", type: "stage.completed", stage: "extract_frames", occurred_at: "2026-12-12T08:00:05Z" }]);
    await waitFor(() => expect(api.callsTo("GET", "/api/v1/pipeline-executions/r1").length).toBeGreaterThan(before));
    await waitFor(() => expect(api.callsTo("GET", /\/api\/v1\/pipeline-executions\?/).length).toBeGreaterThan(1));
  });

  it("shows a clear error when a run does not exist", async () => {
    renderPage("missing");
    expect(await screen.findByText("Run not found")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Back to list" })).toBeInTheDocument();
  });
});
