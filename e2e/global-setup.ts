import net from "node:net";
import path from "node:path";
import { mkdirSync, writeFileSync } from "node:fs";
import { chromium, request, type FullConfig } from "@playwright/test";
import { slotFile, tenantsFile, type Tenant } from "./support/env";

/**
 * The browser must see the same origins a user's browser sees, because CORS and the
 * CSP are pinned to them: the console at http://localhost:3000 and presigned uploads at
 * http://localhost:9000. Inside the compose network, relay both to their services.
 * Bytes pass through unchanged (Host header included), so URL signatures stay valid.
 */
function relay(port: number, target: string): Promise<net.Server> {
  const [host, targetPort] = target.split(":");
  const server = net.createServer((client) => {
    const upstream = net.connect(Number(targetPort), host);
    client.pipe(upstream).pipe(client);
    const close = () => { client.destroy(); upstream.destroy(); };
    client.on("error", close);
    upstream.on("error", close);
  });
  return new Promise((resolve, reject) => server.once("error", reject).listen(port, "127.0.0.1", () => resolve(server)));
}

/**
 * 1. Relays, then fail fast unless the stack is ready.
 * 2. Tenants: with platform-admin credentials (E2E_ADMIN_EMAIL / E2E_ADMIN_PASSWORD) every
 *    run gets two brand-new workspaces; otherwise the configured tenants are used and every
 *    test scopes its data by a run-unique name.
 * 3. One console session per parallel slot, created here once. The server allows 10
 *    sign-ins per 5 minutes per address and per account; the suite respects that control.
 */
export default async function globalSetup(config: FullConfig) {
  const relays = [await relay(3000, process.env.E2E_CONSOLE ?? "frontend:8080"), await relay(9000, process.env.E2E_OBJECT_STORE ?? "minio:9000")];
  const baseURL = config.projects[0].use.baseURL!;
  const api = await request.newContext({ baseURL });
  const ready = await api.get("/health/ready");
  if (!ready.ok()) throw new Error(`stack not ready: GET /health/ready -> ${ready.status()}`);

  const runId = `e2e-${Date.now().toString(36)}`;
  let tenants: Tenant[];
  const adminEmail = process.env.E2E_ADMIN_EMAIL;
  const adminPassword = process.env.E2E_ADMIN_PASSWORD;
  if (adminEmail && adminPassword) {
    const login = await api.post("/api/v1/auth/login", { data: { email: adminEmail, password: adminPassword }, headers: { "X-Token-Transport": "body" } });
    if (!login.ok()) throw new Error(`admin login failed: ${login.status()}`);
    const { access_token: token } = await login.json();
    tenants = [];
    for (const label of ["a", "b"]) {
      const email = `${runId}-${label}@e2e.example`;
      const password = `${runId}-${label}-Passw0rd!`;
      const created = await api.post("/api/v1/admin/tenants", {
        headers: { Authorization: `Bearer ${token}` },
        data: { name: `${runId}-${label}`, admin_email: email, admin_password: password },
      });
      if (!created.ok()) throw new Error(`creating tenant ${label} failed: ${created.status()} ${await created.text()}`);
      tenants.push({ email, password, isolated: true, tenantId: (await created.json()).id });
    }
  } else {
    tenants = [
      { email: process.env.E2E_TENANT_A_EMAIL ?? "load-catalog@load.example", password: process.env.E2E_TENANT_A_PASSWORD ?? "load-catalog-password-1", isolated: false },
      { email: process.env.E2E_TENANT_B_EMAIL ?? "load-smoke@load.example", password: process.env.E2E_TENANT_B_PASSWORD ?? "load-smoke-password-1", isolated: false },
    ];
  }
  mkdirSync(path.dirname(tenantsFile), { recursive: true });

  // One console sign-in per parallel slot. The first one's access token also serves the
  // API helpers of every worker (valid well beyond a run; nobody refreshes it).
  let apiToken = "";
  const browser = await chromium.launch();
  for (let slot = 0; slot < (config.workers || 1); slot++) {
    const context = await browser.newContext({ baseURL });
    const page = await context.newPage();
    await page.goto("/");
    await page.getByLabel("Email").fill(tenants[0].email);
    await page.getByLabel("Password").fill(tenants[0].password);
    const signedIn = page.waitForResponse((r) => r.url().endsWith("/api/v1/auth/login"));
    await page.getByRole("button", { name: "Sign in" }).click();
    const login = await signedIn;
    if (!login.ok()) throw new Error(`tenant A sign-in failed: ${login.status()} ${await login.text()} (the server allows 10 sign-ins per 5 minutes per address: space runs 5 minutes apart)`);
    if (!apiToken) apiToken = (await login.json()).access_token as string;
    await page.getByRole("navigation", { name: "Main" }).waitFor();
    await context.storageState({ path: slotFile(slot) });
    await context.close();
  }
  writeFileSync(tenantsFile, JSON.stringify({ runId, tenants, apiToken, admin: adminEmail ? { email: adminEmail, password: adminPassword } : null }));
  await browser.close();
  await api.dispose();
  return async () => {
    await Promise.all(relays.map((server) => new Promise<void>((resolve) => server.close(() => resolve()))));
  };
}
