// Shared helpers for k6 scripts (k6 runs ES modules, not Node).
import http from "k6/http";
import { check, fail, sleep } from "k6";

export const BASE = __ENV.BASE_URL || "http://host.docker.internal:8000";
export const API = `${BASE}/api/v1`;

export function json(token) {
  return { headers: { "Content-Type": "application/json", ...(token ? { Authorization: `Bearer ${token}` } : {}) } };
}

export function login(email, password) {
  const r = http.post(`${API}/auth/login`, JSON.stringify({ email, password }), json());
  if (!check(r, { "login 200": (x) => x.status === 200 })) fail(`login failed for ${email}: ${r.status} ${r.body}`);
  return r.json("access_token");
}

/** Platform-admin token: an existing session token (SMAS_ADMIN_TOKEN) or a fresh login. */
export function adminToken() {
  if (__ENV.SMAS_ADMIN_TOKEN) return __ENV.SMAS_ADMIN_TOKEN;
  if (__ENV.SMAS_ADMIN_EMAIL && __ENV.SMAS_ADMIN_PASSWORD) return login(__ENV.SMAS_ADMIN_EMAIL, __ENV.SMAS_ADMIN_PASSWORD);
  return null; // reuse workspaces created by an earlier run (REUSE_TENANTS)
}

/** Create (or reuse) a tenant with the given quota and return a token for its admin.
 *  Without an admin token, sign straight into an existing workspace (quota unchanged). */
export function ensureTenant(admin, name, password, quota) {
  const email = `${name}@load.example`;
  if (!admin) {
    // No platform admin: the workspace must already exist with the right quota.
    return login(email, password);
  }
  const list = http.get(`${API}/admin/tenants`, json(admin));
  const existing = (list.json() || []).find((t) => t.name === name);
  if (existing) {
    http.patch(`${API}/admin/tenants/${existing.id}/quota`, JSON.stringify(quota), json(admin));
    if (existing.enforcement && existing.enforcement.state !== "normal") {
      // a previous run's noisy tenant may have been auto-suspended: start clean
      http.post(`${API}/admin/tenants/${existing.id}/enforcement`, JSON.stringify({ action: "restore", reason: "load test reset" }), json(admin));
    }
  } else {
    const r = http.post(`${API}/admin/tenants`, JSON.stringify({ name, admin_email: email, admin_password: password, ...quota }), json(admin));
    if (r.status !== 201) fail(`tenant create failed: ${r.status} ${r.body}`);
  }
  return login(email, password);
}

// When k6 runs in a container, presigned URLs that name "localhost:9000" are
// unreachable. STORAGE_REWRITE="http://localhost:9000=http://host.docker.internal:9000"
// reroutes the connection while keeping the signed Host header intact (SigV4).
const [rewriteFrom, rewriteTo] = (__ENV.STORAGE_REWRITE || "=").split("=");

export function presignedPut(url, body) {
  if (rewriteFrom && url.startsWith(rewriteFrom)) {
    const host = rewriteFrom.replace(/^https?:\/\//, "");
    return http.put(rewriteTo + url.slice(rewriteFrom.length), body, { headers: { Host: host } });
  }
  return http.put(url, body);
}

/** Upload a tiny object through the real multipart flow and register it (upload_only). */
export function seedAsset(token, i) {
  const body = `load-seed-${i}-${"x".repeat(256)}`;
  const created = http.post(`${API}/uploads`, JSON.stringify({
    filename: `seed-${i}.bin`, media_type: "application/octet-stream", asset_type: "raw_file",
    size_bytes: body.length, processing_profile: "upload_only", metadata: { seed: i, site: i % 2 ? "lab" : "field" },
  }), json(token));
  if (created.status !== 201) fail(`upload create failed: ${created.status} ${created.body}`);
  const put = presignedPut(created.json("parts.0.url"), body);
  if (put.status !== 200) fail(`part PUT failed: ${put.status} ${put.body}`);
  http.put(`${API}/uploads/${created.json("upload_id")}/parts/1`, JSON.stringify({ etag: put.headers.Etag || put.headers.ETag, size_bytes: body.length }), json(token));
  const done = http.post(`${API}/uploads/${created.json("upload_id")}/complete`, "{}", json(token));
  if (done.status !== 200) fail(`complete failed: ${done.status} ${done.body}`);
  return done.json("asset.id");
}

/**
 * Search is eventually consistent: a new asset is indexed a few seconds after its upload
 * completes (about 2.6 s on a laptop). Wait until a query finds every seeded asset, so the
 * measured run starts from a settled index instead of counting the indexing delay as errors.
 */
export function waitUntilSearchable(token, ids, query = "seed", timeoutSeconds = 60) {
  const wanted = new Set(ids);
  const deadline = Date.now() + timeoutSeconds * 1000;
  while (Date.now() < deadline) {
    const r = http.post(`${API}/assets/search`, JSON.stringify({ query, sort: "newest", page_size: Math.min(200, ids.length * 2) }), json(token));
    const found = r.status === 200 ? (r.json("items") || []).filter((a) => wanted.has(a.id)).length : 0;
    if (found === wanted.size) return;
    sleep(0.25);
  }
  fail(`seeded assets not searchable within ${timeoutSeconds} s`);
}

/** Link assets into chains so lineage queries have real depth. */
export function seedLineage(token, ids) {
  for (let i = 1; i < ids.length; i += 1) {
    if (i % 5 === 0) continue; // several independent chains
    http.post(`${API}/transformations`, JSON.stringify({ type: "load_derive", inputs: [{ asset_id: ids[i - 1] }], outputs: [{ asset_id: ids[i] }] }), json(token));
  }
}

/**
 * Shared handleSummary: never export setup data (it holds bearer tokens).
 * SUMMARY_PATH=/out/name.json writes the metrics; stdout gets a short readable summary.
 */
export function safeSummary(data) {
  const { setup_data: _omitted, ...rest } = data; // eslint-disable-line no-unused-vars
  const out = {};
  if (__ENV.SUMMARY_PATH) out[__ENV.SUMMARY_PATH] = JSON.stringify(rest, null, 1);
  const lines = [];
  for (const [name, metric] of Object.entries(rest.metrics)) {
    if (!/^(http_reqs|http_req_failed|http_req_duration|checks|dropped_iterations|vus_max)/.test(name)) continue;
    const v = metric.values;
    const shown = "rate" in v && "count" in v ? `${v.count} (${v.rate.toFixed(1)}/s)`
      : "rate" in v ? `${(v.rate * 100).toFixed(2)}%`
      : "p(95)" in v ? `med=${v.med.toFixed(1)}ms p95=${v["p(95)"].toFixed(1)}ms` + ("p(99)" in v ? ` p99=${v["p(99)"].toFixed(1)}ms` : "")
      : JSON.stringify(v);
    const crossed = Object.values(metric.thresholds || {}).some((t) => !t.ok) ? "  ✗ threshold" : "";
    lines.push(`${name.padEnd(55)} ${shown}${crossed}`);
  }
  out.stdout = lines.sort().join("\n") + "\n";
  return out;
}
