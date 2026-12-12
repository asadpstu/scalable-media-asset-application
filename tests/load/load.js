// Ramp + spike profile with a noisy-neighbour tenant.
//
// catalog:  well-behaved tenant, read-heavy mix (70% get, 20% search, 7% lineage, 3% delivery)
//           ramping START -> BASELINE -> SPIKE -> BASELINE requests/s.
// noisy:    a second tenant hammering far above its own budget. Its 429s are
//           expected; the thresholds assert the well-behaved tenant is unaffected.
//
// Results are only meaningful for the hardware they ran on: record them with
// the environment (see docs/SCALABILITY.md). Never extrapolate a laptop run.
import http from "k6/http";
import { check } from "k6";
import { Counter } from "k6/metrics";
import { API, adminToken, ensureTenant, json, seedAsset, seedLineage, safeSummary, waitUntilSearchable } from "./lib.js";

const n = (key, fallback) => Number(__ENV[key] || fallback);
const noisyRejected = new Counter("noisy_rejected");

export const options = {
  discardResponseBodies: false,
  scenarios: {
    catalog: {
      executor: "ramping-arrival-rate",
      exec: "catalog",
      startRate: n("START_RPS", 50),
      timeUnit: "1s",
      preAllocatedVUs: n("PREALLOCATED_VUS", 200),
      maxVUs: n("MAX_VUS", 2000),
      stages: [
        { target: n("BASELINE_RPS", 1000), duration: __ENV.WARMUP || "2m" },
        { target: n("SPIKE_RPS", 10000), duration: __ENV.RAMP || "2m" },
        { target: n("SPIKE_RPS", 10000), duration: __ENV.HOLD || "5m" },
        { target: n("BASELINE_RPS", 1000), duration: __ENV.COOLDOWN || "2m" },
      ],
    },
    noisy: {
      executor: "constant-arrival-rate",
      exec: "noisy",
      rate: n("NOISY_RPS", 200),
      timeUnit: "1s",
      duration: __ENV.NOISY_DURATION || "5m",
      startTime: __ENV.WARMUP || "2m",
      preAllocatedVUs: 50,
      maxVUs: 400,
    },
  },
  thresholds: {
    "http_req_failed{scenario:catalog}": ["rate<0.001"],
    "http_req_duration{scenario:catalog,op:get}": ["p(95)<100", "p(99)<250"],
    "http_req_duration{scenario:catalog,op:search}": ["p(95)<400"],
    "http_req_duration{scenario:catalog,op:lineage}": ["p(95)<300"],
    "checks{scenario:catalog}": ["rate>0.999"],
  },
};

export function setup() {
  const admin = adminToken();
  const good = ensureTenant(admin, "load-catalog", "load-catalog-password-1", {
    requests_per_second: 50000, burst: 100000, max_inflight_requests: 10000,
  });
  const noisy = ensureTenant(admin, "load-noisy", "load-noisy-password-1", {
    requests_per_second: 20, burst: 40, max_inflight_requests: 10,
  });
  const ids = Array.from({ length: n("SEED_ASSETS", 60) }, (_, i) => seedAsset(good, i));
  seedLineage(good, ids);
  waitUntilSearchable(good, ids);
  // The noisy tenant needs no data of its own (and may still be suspended by a
  // previous run): it reads the good tenant's assets, which must stay invisible.
  return { good, noisy, ids };
}

// Read mix, overridable for experiments: MIX="get=70,search=20,lineage=7,delivery=3"
const MIX = Object.fromEntries((__ENV.MIX || "get=70,search=20,lineage=7,delivery=3").split(",").map((part) => {
  const [op, weight] = part.split("=");
  return [op.trim(), Number(weight)];
}));
const MIX_TOTAL = Object.values(MIX).reduce((sum, weight) => sum + weight, 0);
const cut = (...ops) => ops.reduce((sum, op) => sum + (MIX[op] || 0), 0) / MIX_TOTAL;

export function catalog(data) {
  const id = data.ids[Math.floor(Math.random() * data.ids.length)];
  const roll = Math.random();
  const opts = (op) => ({ ...json(data.good), tags: { op } });
  if (roll < cut("get")) {
    check(http.get(`${API}/assets/${id}`, opts("get")), { "get 200": (r) => r.status === 200 });
  } else if (roll < cut("get", "search")) {
    check(http.post(`${API}/assets/search`, JSON.stringify({ query: "seed", page_size: 20 }), opts("search")), { "search 200": (r) => r.status === 200 });
  } else if (roll < cut("get", "search", "lineage")) {
    check(http.get(`${API}/assets/${id}/descendants?limit=50`, opts("lineage")), { "lineage 200": (r) => r.status === 200 });
  } else {
    check(http.get(`${API}/assets/${id}/download`, opts("delivery")), { "delivery 200": (r) => r.status === 200 });
  }
}

export function noisy(data) {
  const id = data.ids[Math.floor(Math.random() * data.ids.length)];
  const r = http.get(`${API}/assets/${id}`, { ...json(data.noisy), tags: { op: "noisy" } });
  if (r.status === 429) noisyRejected.add(1);
  check(r, {
    "noisy never sees another tenant's asset": (x) => x.status !== 200,
    "noisy gets 404 or 429 (never 5xx)": (x) => x.status === 404 || x.status === 429,
  });
}

export const handleSummary = safeSummary; // setup data (tokens) never leaves the run
