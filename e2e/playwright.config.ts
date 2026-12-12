import { defineConfig, devices } from "@playwright/test";

/**
 * End-to-end suite against the running compose stack. `run.sh` starts it in the
 * official Playwright image on the compose network; global setup relays the public
 * origins (console http://localhost:3000, object store http://localhost:9000), so the
 * browser meets the production CORS policy, CSP and Secure refresh cookie unchanged.
 */
export default defineConfig({
  testDir: "./tests",
  globalSetup: "./global-setup.ts",
  fullyParallel: false,
  workers: 2,
  retries: 0, // a flaky test is a bug to fix, not to retry away
  forbidOnly: true,
  timeout: 120_000,
  expect: { timeout: 15_000 },
  reporter: [
    ["list"],
    ["junit", { outputFile: "test-results/junit.xml" }],
    ["html", { outputFolder: "playwright-report", open: "never" }],
  ],
  use: {
    baseURL: process.env.E2E_BASE_URL ?? "http://localhost:3000",
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
    video: "retain-on-failure",
    actionTimeout: 15_000,
    navigationTimeout: 30_000,
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"], viewport: { width: 1440, height: 900 } } }],
});
