import { readFileSync } from "node:fs";
import path from "node:path";

export interface Tenant {
  email: string;
  password: string;
  /** Created for this run only (platform-admin credentials were provided). */
  isolated: boolean;
  tenantId?: string;
}

export interface RunEnv {
  runId: string;
  /** Tenant A access token from global setup, shared by every worker. */
  apiToken: string;
  tenants: [Tenant, Tenant];
  admin: { email: string; password: string } | null;
}

/** Outside test-results/, which Playwright empties at the start of a run. */
export const tenantsFile = path.join(process.cwd(), ".run", "run-env.json");

export function runEnv(): RunEnv {
  return JSON.parse(readFileSync(tenantsFile, "utf8")) as RunEnv;
}

/** Console sign-in state for one parallel slot (stable across worker restarts). */
export const slotFile = (slot: number) => path.join(process.cwd(), ".run", `console-${slot}.json`);
