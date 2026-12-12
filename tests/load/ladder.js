// Performance ladder: open-model steps of a fixed arrival rate (default 300 → 1,000 →
// 2,500 → 5,000 → 10,000 req/s), one tenant's catalog read mix, one setup for all steps.
// Every step reports its own p50/p95/p99, error rate, dropped iterations and achieved
// throughput, and passes only when it SUSTAINS the target: achieved ≥ 95% of target,
// errors < 1%, p95 < 500 ms, p99 < 1 s. A step that fails is recorded as failed.
//
//   make load-ladder                    # all five steps, 60 s each
//   make load-ladder STEPS=300,1000 STEP_DURATION=120s
import http from "k6/http";
import { check } from "k6";
import { Counter } from "k6/metrics";
import { API, ensureTenant, json, seedAsset, seedLineage, safeSummary, waitUntilSearchable } from "./lib.js";

const STEPS = (__ENV.STEPS || "300,1000,2500,5000,10000").split(",").map(Number);
const STEP_SECONDS = parseInt(__ENV.STEP_DURATION || "60s", 10);
const PAUSE_SECONDS = parseInt(__ENV.STEP_PAUSE || "20s", 10); // let queues drain between steps
const MAX_VUS = Number(__ENV.MAX_VUS || 4000);

const served = new Counter("step_served"); // responses received in the step (any status)

const scenarios = {};
const thresholds = {};
STEPS.forEach((rate, i) => {
  const name = `rps_${rate}`;
  scenarios[name] = {
    executor: "constant-arrival-rate",
    rate,
    timeUnit: "1s",
    duration: `${STEP_SECONDS}s`,
    startTime: `${i * (STEP_SECONDS + PAUSE_SECONDS)}s`,
    preAllocatedVUs: Math.min(MAX_VUS, Math.max(50, Math.ceil(rate / 10))),
    maxVUs: MAX_VUS,
    gracefulStop: "5s",
    tags: { step: String(rate) },
  };
  // the thresholds double as the per-step metrics in the summary
  thresholds[`http_req_duration{step:${rate}}`] = ["p(95)<500", "p(99)<1000"];
  thresholds[`http_req_failed{step:${rate}}`] = ["rate<0.01"];
  thresholds[`step_served{step:${rate}}`] = [`count>=${Math.floor(rate * STEP_SECONDS * 0.95)}`];
  thresholds[`dropped_iterations{scenario:${name}}`] = [`count<=${Math.floor(rate * STEP_SECONDS * 0.05)}`];
});

export const options = {
  scenarios,
  thresholds,
  summaryTrendStats: ["med", "p(95)", "p(99)", "max"],
};

export function setup() {
  const good = ensureTenant(null, "load-catalog", "load-catalog-password-1", {});
  const ids = Array.from({ length: Number(__ENV.SEED_ASSETS || 40) }, (_, i) => seedAsset(good, i));
  seedLineage(good, ids);
  waitUntilSearchable(good, ids);
  return { good, ids };
}

const MIX = (__ENV.MIX || "get=70,search=20,lineage=7,delivery=3").split(",").map((p) => p.split("=")).map(([op, w]) => [op, Number(w)]);
const TOTAL = MIX.reduce((s, [, w]) => s + w, 0);

export default function (data) {
  const id = data.ids[Math.floor(Math.random() * data.ids.length)];
  let roll = Math.random() * TOTAL;
  const op = MIX.find(([, w]) => (roll -= w) < 0)[0];
  // bodies are not needed for the measured requests; setup keeps its bodies (it reads ids)
  const opts = { ...json(data.good), tags: { op }, responseType: "none" };
  const r =
    op === "get" ? http.get(`${API}/assets/${id}`, opts)
    : op === "search" ? http.post(`${API}/assets/search`, JSON.stringify({ query: "seed", page_size: 20 }), opts)
    : op === "lineage" ? http.get(`${API}/assets/${id}/descendants?limit=50`, opts)
    : http.get(`${API}/assets/${id}/download`, opts);
  if (r.status !== 0) served.add(1);
  check(r, { ok: (x) => x.status === 200 });
}

export const handleSummary = safeSummary; // setup data (tokens) never leaves the run
