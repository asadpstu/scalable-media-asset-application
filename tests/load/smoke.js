// Correctness smoke: every hot endpoint answers correctly at low rate. CI-safe (~40 s).
import http from "k6/http";
import { check, sleep } from "k6";
import { API, adminToken, ensureTenant, json, seedAsset, seedLineage, safeSummary, waitUntilSearchable } from "./lib.js";

export const options = {
  vus: 5,
  duration: __ENV.DURATION || "30s",
  thresholds: { checks: ["rate==1"], http_req_failed: ["rate<0.01"], "http_req_duration{op:get}": ["p(95)<300"] },
};

export function setup() {
  const admin = adminToken();
  const token = ensureTenant(admin, "load-smoke", "load-smoke-password-1", { requests_per_second: 2000, burst: 4000, max_inflight_requests: 500 });
  const ids = Array.from({ length: 10 }, (_, i) => seedAsset(token, i));
  seedLineage(token, ids);
  waitUntilSearchable(token, ids);
  return { token, ids };
}

export default function (data) {
  const id = data.ids[Math.floor(Math.random() * data.ids.length)];
  check(http.get(`${API}/assets/${id}`, { ...json(data.token), tags: { op: "get" } }), { "get 200": (r) => r.status === 200 });
  check(http.post(`${API}/assets/search`, JSON.stringify({ query: "seed", page_size: 5 }), { ...json(data.token), tags: { op: "search" } }),
    { "search 200": (r) => r.status === 200 && r.json("items").length > 0 });
  check(http.get(`${API}/assets/${id}/ancestors?limit=10`, { ...json(data.token), tags: { op: "lineage" } }), { "ancestors 200": (r) => r.status === 200 });
  check(http.get(`${API}/assets/${id}/download`, { ...json(data.token), tags: { op: "delivery" } }), { "delivery 200": (r) => r.status === 200 });
  sleep(0.2);
}

export const handleSummary = safeSummary; // setup data (tokens) never leaves the run
