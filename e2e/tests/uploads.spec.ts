import type { Page, Route } from "@playwright/test";
import { bytesFor, expect, sha256, test, uniqueName, type ApiClient } from "../support/fixtures";

const MiB = 1024 * 1024;
const STORE = "http://localhost:9000/**";
const partOf = (url: string) => Number(new URL(url).searchParams.get("partNumber"));
const jobRow = (page: Page, name: string) => page.locator(".job-row").filter({ hasText: name });

async function chooseFile(page: Page, name: string, data: Buffer, mimeType = "application/octet-stream") {
  // the console asks before leaving with uploads in flight; these tests leave on purpose
  page.on("dialog", (dialog) => void (dialog.type() === "beforeunload" ? dialog.accept() : dialog.dismiss()));
  await page.goto("/#/upload");
  await page.locator('input[type="file"]').setInputFiles({ name, mimeType, buffer: data });
  await expect(page.getByRole("list", { name: "Files to upload" })).toContainText(name);
}

interface StoredAsset { id: string; filename: string; status: string; size_bytes: number; checksum_sha256?: string | null }

/** Follow the row's "Open asset" link, as a user would, and read the asset it opens. */
async function openUploadedAsset(page: Page, api: ApiClient, name: string): Promise<StoredAsset> {
  await jobRow(page, name).getByRole("button", { name: "Open asset" }).click();
  await expect(page).toHaveURL(/#\/assets\/[0-9a-f-]{36}$/);
  const asset = await api.get<StoredAsset>(`/assets/${page.url().split("/").pop()}`);
  expect(asset).toMatchObject({ filename: name, status: "available" });
  return asset;
}


test.describe("multipart upload", () => {
  test("an interrupted upload resumes from the parts already stored", async ({ consolePage: page, apiA, created }) => {
    const name = uniqueName("interrupted", "bin");
    const data = bytesFor(name, 20 * MiB); // three 8 MiB parts
    let online = true;
    const storePuts: number[] = [];
    await page.route(STORE, async (route: Route) => {
      const part = partOf(route.request().url());
      storePuts.push(part);
      if (online || part === 1) return route.continue();
      return route.abort("internetdisconnected");
    });
    await chooseFile(page, name, data);
    online = false; // the network drops for every part but the first
    const firstRecorded = page.waitForResponse((r) => /\/api\/v1\/uploads\/[^/]+\/parts\/1$/.test(r.url()) && r.ok());
    await page.getByRole("button", { name: "Start upload" }).click();
    await firstRecorded;
    await expect(jobRow(page, name).getByRole("button", { name: "Resume" })).toBeVisible({ timeout: 60_000 });
    await expect(jobRow(page, name)).toContainText(/part 1 of 3/);

    online = true;
    const before = storePuts.length;
    await jobRow(page, name).getByRole("button", { name: "Resume" }).click();
    await expect(jobRow(page, name).getByRole("button", { name: "Open asset" })).toBeVisible({ timeout: 60_000 });
    expect(storePuts.slice(before)).not.toContain(1); // part 1 was never sent again

    const asset = await openUploadedAsset(page, apiA, name);
    created.push(asset.id);
    expect(asset.size_bytes).toBe(data.length);
    if (asset.checksum_sha256) expect(asset.checksum_sha256).toBe(sha256(data));
  });

  test("a page reload mid-upload offers the saved upload and finishes it", async ({ consolePage: page, apiA, created }) => {
    const name = uniqueName("reloaded", "bin");
    const data = bytesFor(name, 20 * MiB);
    let release: () => void = () => undefined;
    const held = new Promise<void>((resolve) => (release = resolve));
    await page.route(STORE, async (route) => {
      if (partOf(route.request().url()) === 1) return route.continue();
      await held; // parts 2 and 3 never leave the browser before the reload
      return route.abort("aborted").catch(() => undefined); // the reload may have cancelled it already
    });
    await chooseFile(page, name, data);
    const firstRecorded = page.waitForResponse((r) => /\/api\/v1\/uploads\/[^/]+\/parts\/1$/.test(r.url()) && r.ok());
    await page.getByRole("button", { name: "Start upload" }).click();
    await firstRecorded;

    await page.unroute(STORE);
    release();
    await page.reload();
    const saved = page.locator(".job-row").filter({ hasText: name });
    await expect(page.getByText("Unfinished uploads from an earlier visit")).toBeVisible();
    await saved.getByRole("button", { name: "Resume" }).click();
    await expect(jobRow(page, name).getByRole("button", { name: "Open asset" })).toBeVisible({ timeout: 60_000 });
    const asset = await openUploadedAsset(page, apiA, name);
    created.push(asset.id);
    expect(asset.size_bytes).toBe(data.length);
  });

  test("an expired upload says so and can be started again", async ({ consolePage: page, apiA, created }) => {
    const name = uniqueName("expired", "bin");
    const data = bytesFor(name, 20 * MiB);
    let release: () => void = () => undefined;
    const held = new Promise<void>((resolve) => (release = resolve));
    await page.route(STORE, async (route) => {
      if (partOf(route.request().url()) === 1) return route.continue();
      await held;
      return route.abort("aborted").catch(() => undefined);
    });
    await chooseFile(page, name, data);
    const firstRecorded = page.waitForResponse((r) => /\/api\/v1\/uploads\/[^/]+\/parts\/1$/.test(r.url()) && r.ok());
    await page.getByRole("button", { name: "Start upload" }).click();
    const recorded = await firstRecorded;
    const uploadId = recorded.url().split("/uploads/")[1].split("/")[0];
    await page.unroute(STORE);
    release();
    await page.reload();

    // The server expires sessions after 24 h; the clock cannot be moved in an end-to-end run,
    // so the session state the server reports after expiry is substituted for this one upload.
    await page.route(`**/api/v1/uploads/${uploadId}`, async (route) => {
      if (route.request().method() !== "GET") return route.continue();
      const real = await route.fetch();
      await route.fulfill({ response: real, json: { ...(await real.json()), status: "expired" } });
    });
    await page.locator(".job-row").filter({ hasText: name }).getByRole("button", { name: "Resume" }).click();
    await expect(jobRow(page, name)).toContainText("This upload expired");
    await expect(jobRow(page, name).getByRole("button", { name: "Resume" })).toHaveCount(0);
    await jobRow(page, name).getByRole("button", { name: "Start again" }).click();
    await expect(jobRow(page, name).getByRole("button", { name: "Open asset" })).toBeVisible({ timeout: 60_000 });
    const asset = await openUploadedAsset(page, apiA, name);
    created.push(asset.id);
    expect(asset.size_bytes).toBe(data.length);
    await apiA.raw.delete(`/api/v1/uploads/${uploadId}`, { headers: apiA.headers }); // release the abandoned session
  });
});

test.describe("upload contract (API, as the console uses it)", () => {
  async function createAndSend(api: ApiClient, name: string, data: Buffer, checksum?: string) {
    const created = await api.post<{ upload_id: string; asset_id: string; parts: Array<{ part_number: number; url: string }> }>(
      "/uploads",
      { filename: name, media_type: "application/octet-stream", asset_type: "dataset_export", size_bytes: data.length, processing_profile: "upload_only", ...(checksum ? { checksum_sha256: checksum } : {}) },
      201,
    );
    const put = await api.raw.put(created.parts[0].url, { data });
    expect(put.status()).toBe(200);
    await api.raw.put(`/api/v1/uploads/${created.upload_id}/parts/1`, {
      headers: api.headers,
      data: { etag: put.headers()["etag"], size_bytes: data.length },
    });
    return created;
  }

  test("completing twice returns the same asset and starts nothing twice", async ({ apiA, created }) => {
    const name = uniqueName("twice", "bin");
    const data = bytesFor(name, 4096);
    const upload = await createAndSend(apiA, name, data, sha256(data));
    created.push(upload.asset_id);
    const first = await apiA.post<{ asset: { id: string; status: string; checksum_sha256: string }; pipeline_execution: { id: string } | null }>(`/uploads/${upload.upload_id}/complete`, {});
    const second = await apiA.post<typeof first>(`/uploads/${upload.upload_id}/complete`, {});
    expect(second.asset.id).toBe(first.asset.id);
    expect(second.pipeline_execution?.id ?? null).toBe(first.pipeline_execution?.id ?? null);
    expect(first.asset).toMatchObject({ status: "available", checksum_sha256: sha256(data) });
  });

  test("stored bytes that do not match the declared SHA-256 are refused", async ({ apiA, created }) => {
    const name = uniqueName("checksum", "bin");
    const data = bytesFor(name, 4096);
    const upload = await createAndSend(apiA, name, data, sha256(Buffer.from("something else")));
    created.push(upload.asset_id);
    const response = await apiA.raw.post(`/api/v1/uploads/${upload.upload_id}/complete`, { headers: apiA.headers, data: {} });
    expect(response.status()).toBe(409);
    expect((await response.json()).code).toBe("upload_checksum_mismatch");
    const asset = await apiA.raw.get(`/api/v1/assets/${upload.asset_id}`, { headers: apiA.headers });
    if (asset.ok()) expect((await asset.json()).status).not.toBe("available");
  });
});
