// Closed-loop capacity probe: VUS clients send the catalog read mix back to back,
// so requests/s = what the stack actually serves (no offered-load guesswork).
// Compare runs on the same machine only; see docs/SCALABILITY.md.
import http from "k6/http";
import { check } from "k6";
import { API, ensureTenant, json, seedAsset, seedLineage, safeSummary, waitUntilSearchable } from "./lib.js";

export const options = {
  scenarios: { catalog: { executor: "constant-vus", vus: Number(__ENV.VUS || 64), duration: __ENV.DURATION || "60s" } },
  summaryTrendStats: ["med", "p(95)", "p(99)"],
};

export function setup() {
  const good = ensureTenant(null, "load-catalog", "load-catalog-password-1", {});
  const ids = Array.from({ length: Number(__ENV.SEED_ASSETS || 60) }, (_, i) => seedAsset(good, i));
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
  const opts = { ...json(data.good), tags: { op } };
  const r =
    op === "get" ? http.get(`${API}/assets/${id}`, opts)
    : op === "search" ? http.post(`${API}/assets/search`, JSON.stringify({ query: "seed", page_size: 20 }), opts)
    : op === "lineage" ? http.get(`${API}/assets/${id}/descendants?limit=50`, opts)
    : http.get(`${API}/assets/${id}/download`, opts);
  check(r, { ok: (x) => x.status === 200 });
}

export const handleSummary = safeSummary; // setup data (tokens) never leaves the run
