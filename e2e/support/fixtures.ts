/**
 * Shared fixtures: API helpers (same contract the console uses), UI sign-in, data
 * scoped to this run, and cleanup. No fixed sleeps anywhere: waiting is always on
 * an observable condition (expect.poll / web-first assertions / waitForResponse).
 */
import { expect, test as base, type APIRequestContext, type Page } from "@playwright/test";
import { createHash, randomBytes } from "node:crypto";
import { readFileSync, writeFileSync } from "node:fs";
import { runEnv, slotFile, type Tenant } from "./env";

const BODY = { "X-Token-Transport": "body" };

export interface ApiClient {
  token: string;
  get: <T = unknown>(path: string) => Promise<T>;
  post: <T = unknown>(path: string, data?: unknown, expected?: number) => Promise<T>;
  raw: APIRequestContext;
  headers: Record<string, string>;
}

export async function apiClient(request: APIRequestContext, tenant: Tenant, existingToken?: string): Promise<ApiClient> {
  let token = existingToken;
  if (!token) {
    const login = await request.post("/api/v1/auth/login", { data: { email: tenant.email, password: tenant.password }, headers: BODY });
    expect(login.status(), await login.text()).toBe(200);
    token = (await login.json()).access_token as string;
  }
  const headers = { Authorization: `Bearer ${token}` };
  return {
    token,
    raw: request,
    headers,
    get: async (path) => {
      const response = await request.get(`/api/v1${path}`, { headers });
      expect(response.status(), `${path}: ${await response.text()}`).toBe(200);
      return response.json();
    },
    post: async (path, data, expected = 200) => {
      const response = await request.post(`/api/v1${path}`, { headers, data });
      expect(response.status(), `${path}: ${await response.text()}`).toBe(expected);
      return response.status() === 204 ? undefined : response.json();
    },
  };
}

export async function signIn(page: Page, tenant: Tenant, hash = ""): Promise<void> {
  await page.goto(`/${hash}`);
  await page.getByLabel("Email").fill(tenant.email);
  await page.getByLabel("Password").fill(tenant.password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("navigation", { name: "Main" })).toBeVisible();
}

/** Deterministic pseudo-random bytes (seeded per name) so failures reproduce exactly. */
export function bytesFor(name: string, size: number): Buffer {
  const out = Buffer.alloc(size);
  let block = createHash("sha256").update(name).digest();
  for (let offset = 0; offset < size; offset += block.length) {
    block.copy(out, offset);
    block = createHash("sha256").update(block).digest();
  }
  return out;
}

export function sha256(data: Buffer): string {
  return createHash("sha256").update(data).digest("hex");
}

export function uniqueName(prefix: string, extension: string): string {
  return `${runEnv().runId}-${prefix}-${randomBytes(3).toString("hex")}.${extension}`;
}

interface Fixtures {
  env: ReturnType<typeof runEnv>;
  tenantA: Tenant;
  tenantB: Tenant;
  /** Signed-in console page for tenant A (the worker's session, see consoleState). */
  consolePage: Page;
  /** Asset ids created by the test: deleted afterwards whatever the outcome. */
  created: string[];
}

interface WorkerFixtures {
  workerEnv: ReturnType<typeof runEnv>;
  /** Tenant A over the API, with the token global setup obtained. */
  apiA: ApiClient;
}

export const test = base.extend<Fixtures, WorkerFixtures>({
  workerEnv: [async ({}, use) => use(runEnv()), { scope: "worker" }],
  env: async ({ workerEnv }, use) => use(workerEnv),
  tenantA: async ({ env }, use) => use(env.tenants[0]),
  tenantB: async ({ env }, use) => use(env.tenants[1]),
  apiA: [
    async ({ playwright, workerEnv }, use, workerInfo) => {
      const request = await playwright.request.newContext({ baseURL: workerInfo.project.use.baseURL });
      await use(await apiClient(request, workerEnv.tenants[0], workerEnv.apiToken));
      await request.dispose();
    },
    { scope: "worker" },
  ],
  created: async ({ apiA }, use) => {
    const ids: string[] = [];
    await use(ids);
    for (const id of ids) {
      const response = await apiA.raw.delete(`/api/v1/assets/${id}`, { headers: apiA.headers });
      expect([204, 404]).toContain(response.status()); // already deleted by the test is fine
    }
  },
  /**
   * The console signed in as tenant A, from this parallel slot's session (created once in
   * global setup). Refresh tokens rotate on every use, so the rotated cookie is written
   * back for the next test in the slot; tests in one slot never run at the same time.
   */
  consolePage: async ({ browser }, use, testInfo) => {
    const file = slotFile(testInfo.parallelIndex);
    const context = await browser.newContext({ storageState: JSON.parse(readFileSync(file, "utf8")) });
    const page = await context.newPage();
    const refreshed = page.waitForResponse((r) => r.url().endsWith("/api/v1/auth/refresh"));
    await page.goto("/");
    expect((await refreshed).status(), "the carried-over refresh cookie is accepted").toBe(200);
    await expect(page.getByRole("navigation", { name: "Main" })).toBeVisible();
    try {
      await use(page);
    } finally {
      writeFileSync(file, JSON.stringify(await context.storageState()));
      await context.close();
    }
  },
});

export { expect };
