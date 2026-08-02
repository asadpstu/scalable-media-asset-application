import http from "k6/http";
import { check, sleep } from "k6";

const base = __ENV.BASE_URL || "http://host.docker.internal:8000";
const email = __ENV.SMAS_ADMIN_EMAIL;
const password = __ENV.SMAS_ADMIN_PASSWORD;

export const options = {
  scenarios: {
    interactive_catalog: {
      executor: "ramping-arrival-rate",
      startRate: Number(__ENV.START_RPS || 50),
      timeUnit: "1s",
      preAllocatedVUs: Number(__ENV.PREALLOCATED_VUS || 200),
      maxVUs: Number(__ENV.MAX_VUS || 2000),
      stages: [
        { target: Number(__ENV.BASELINE_RPS || 1000), duration: __ENV.WARMUP || "2m" },
        { target: Number(__ENV.SPIKE_RPS || 10000), duration: __ENV.RAMP || "2m" },
        { target: Number(__ENV.SPIKE_RPS || 10000), duration: __ENV.HOLD || "5m" },
        { target: Number(__ENV.BASELINE_RPS || 1000), duration: "2m" },
      ],
      exec: "catalogFlow",
    },
  },
  thresholds: {
    http_req_failed: ["rate<0.001"],
    http_req_duration: ["p(95)<500", "p(99)<1200"],
    checks: ["rate>0.999"],
  },
};

export function setup() {
  if (!email || !password) throw new Error("Set SMAS_ADMIN_EMAIL and SMAS_ADMIN_PASSWORD");
  const response = http.post(
    `${base}/api/v1/auth/login`,
    JSON.stringify({ email, password }),
    { headers: { "Content-Type": "application/json" } },
  );
  check(response, { "login succeeds": (r) => r.status === 200 });
  return { token: response.json("access_token") };
}

export function catalogFlow(data) {
  const headers = { Authorization: `Bearer ${data.token}`, "Content-Type": "application/json" };
  const search = http.post(
    `${base}/api/v1/assets/search`,
    JSON.stringify({ page_size: 30 }),
    { headers, tags: { operation: "asset_search" } },
  );
  const ok = check(search, {
    "search returns 200": (r) => r.status === 200,
    "search returns items array": (r) => Array.isArray(r.json("items")),
  });
  if (ok) {
    const items = search.json("items") || [];
    if (items.length > 0) {
      const assetId = items[Math.floor(Math.random() * items.length)].id;
      check(http.get(`${base}/api/v1/assets/${assetId}`, { headers, tags: { operation: "asset_lookup" } }), { "asset lookup returns 200": (r) => r.status === 200 });
      if (Math.random() < 0.15) check(http.get(`${base}/api/v1/assets/${assetId}/lineage?max_depth=4`, { headers, tags: { operation: "lineage" } }), { "lineage returns 200": (r) => r.status === 200 });
      if (Math.random() < 0.15) check(http.get(`${base}/api/v1/assets/${assetId}/download`, { headers, tags: { operation: "delivery_authorization" } }), { "delivery decision is valid": (r) => [200, 409].includes(r.status) });
    }
  }
  sleep(Math.random() * 0.1);
}
