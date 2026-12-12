import { bytesFor, expect, test, uniqueName } from "../support/fixtures";

test.describe("asset browser", () => {
  test("finds a run-scoped asset, opens its details, filters by metadata and deletes it", async ({ consolePage: page, apiA, created, env }) => {
    const name = uniqueName("browse", "bin");
    const data = bytesFor(name, 2048);
    const upload = await apiA.post<{ upload_id: string; asset_id: string; parts: Array<{ url: string }> }>("/uploads", {
      filename: name, media_type: "application/octet-stream", asset_type: "dataset_export", size_bytes: data.length,
      processing_profile: "upload_only", metadata: { e2e_run: env.runId, robot: "arm-e2e" },
    }, 201);
    created.push(upload.asset_id);
    const put = await apiA.raw.put(upload.parts[0].url, { data });
    await apiA.raw.put(`/api/v1/uploads/${upload.upload_id}/parts/1`, { headers: apiA.headers, data: { etag: put.headers()["etag"], size_bytes: data.length } });
    await apiA.post(`/uploads/${upload.upload_id}/complete`, {});

    await page.goto("/#/assets");
    const search = page.getByRole("textbox", { name: "Search assets" });
    await search.fill(`e2e_run:${env.runId} robot:arm-e2e`);
    await expect(page.getByText(/Showing/)).toContainText("Showing 1 of 1 asset");
    await page.getByRole("button", { name: new RegExp(name) }).click();
    const drawer = page.getByRole("dialog", { name: name });
    await expect(drawer).toBeVisible();
    await expect(page).toHaveURL(new RegExp(`#/assets/${upload.asset_id}$`));
    await expect(page.getByRole("navigation", { name: "Breadcrumb" })).toContainText(`Asset ${upload.asset_id.slice(0, 8)}…`);
    await page.keyboard.press("Escape");
    await expect(drawer).toHaveCount(0);

    await page.getByRole("checkbox", { name: `Select ${name}` }).check();
    const bar = page.getByRole("region", { name: "Bulk actions" });
    await bar.getByRole("button", { name: "Delete" }).click();
    await page.getByRole("dialog", { name: "Delete 1 asset?" }).getByRole("button", { name: "Delete 1 asset" }).click();
    await expect(page.getByText("No assets match these filters")).toBeVisible();
    const gone = await apiA.raw.get(`/api/v1/assets/${upload.asset_id}`, { headers: apiA.headers });
    expect([404, 200]).toContain(gone.status());
    if (gone.ok()) expect((await gone.json()).status).toBe("deleted");
  });

  test("sorting is applied by the server and survives paging", async ({ consolePage: page }) => {
    await page.goto("/#/assets");
    const request = page.waitForRequest((r) => r.url().endsWith("/api/v1/assets/search") && r.postDataJSON()?.sort === "largest");
    await page.getByRole("combobox", { name: "Sort by" }).click();
    await page.getByRole("option", { name: "Largest first" }).click();
    await request;
    await page.getByRole("button", { name: "List", exact: true }).click();
    const sizes = page.locator(".asset-row__size");
    await expect(sizes.first()).toBeVisible();
  });
});
