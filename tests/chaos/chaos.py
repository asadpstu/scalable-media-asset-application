#!/usr/bin/env python3
"""Fault injection against the running docker compose stack.

    python3 tests/chaos/chaos.py [scenario ...] [--report docs/evidence/chaos/report.json]

Scenarios (default: all):
  postgres-outage      stop PostgreSQL for HOLD seconds, then start it
  postgres-freeze      pause PostgreSQL (process frozen: hung server / partition)
  pgbouncer-restart    restart the transaction pooler the API uses
  redis-broker-outage  stop the Celery broker while jobs are being submitted
  redis-cache-outage   stop the cache / rate-limit Redis

For every scenario, while two tenants send steady read traffic and submit
integrity_check pipelines before, during and after the fault, it records:
  detection_s     fault start -> /health/ready first reports not-ready or degraded
  recovery_s      fault end   -> ready again AND 5 s of error-free traffic
  error_rate      failed / total requests, during the fault and after recovery
  duplicates      executions whose "pipeline.completed" event was emitted more than once
  consistency     every accepted execution terminal; none left running/queued;
                  per-tenant concurrency never above the tenant's max_concurrent_jobs
  queue_backlog   peak Celery queue length and pending outbox events, and their drain time
  fairness        per-tenant completion latency (p50 / max) after recovery

Standard library only. Uses the existing load-test workspaces (created by the k6
setup), so it needs no platform-admin credentials.
"""
from __future__ import annotations

import argparse
import json
import random
import statistics
import subprocess
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone

BASE = "http://localhost:8000"
TENANTS = {"A": ("load-catalog@load.example", "load-catalog-password-1"),
           "B": ("load-smoke@load.example", "load-smoke-password-1")}  # both unthrottled at this rate
HOLD_SECONDS = 20
TRAFFIC_THREADS_PER_TENANT = 3
JOBS_PER_PHASE = 3   # per tenant and phase (before, during, after): 9 < the active-pipeline cap
SETTLE_TIMEOUT = 300


def compose(*args: str, check: bool = True) -> str:
    done = subprocess.run(["docker", "compose", *args], capture_output=True, text=True, timeout=180)
    if check and done.returncode != 0:
        raise RuntimeError(f"docker compose {' '.join(args)}: {done.stderr.strip()[-400:]}")
    return done.stdout


def sql(query: str) -> list[list[str]]:
    out = compose("exec", "-T", "postgres", "sh", "-c",
                  f'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -AtF "|" -c "{query}"')
    return [line.split("|") for line in out.strip().splitlines() if line]


def http(method: str, path: str, token: str | None = None, body: dict | None = None,
         timeout: float = 10.0) -> tuple[int, dict | list | None]:
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(BASE + path, data=data, method=method)
    request.add_header("Content-Type", "application/json")
    request.add_header("X-Token-Transport", "body")
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
            return response.status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as error:
        try:
            return error.code, json.loads(error.read() or b"null")
        except ValueError:
            return error.code, None
    except Exception:
        return 0, None  # connection refused / reset / timeout


@dataclass
class Session:
    name: str
    email: str
    password: str
    token: str = ""
    refresh: str = ""
    lock: threading.Lock = field(default_factory=threading.Lock)

    def login(self) -> None:
        status, body = http("POST", "/api/v1/auth/login", body={"email": self.email, "password": self.password})
        if status != 200 or not isinstance(body, dict):
            raise RuntimeError(f"login for {self.name} failed: {status}")
        self.token, self.refresh = body["access_token"], body["refresh_token"]

    def call(self, method: str, path: str, body: dict | None = None) -> tuple[int, dict | list | None]:
        status, payload = http(method, path, self.token, body)
        if status == 401:
            with self.lock:
                code, fresh = http("POST", "/api/v1/auth/refresh", body={"refresh_token": self.refresh})
                if code == 200 and isinstance(fresh, dict):
                    self.token, self.refresh = fresh["access_token"], fresh["refresh_token"]
                elif code != 409:
                    self.login()
            status, payload = http(method, path, self.token, body)
        return status, payload


@dataclass
class Recorder:
    t0: float
    requests: list[tuple[float, str, int]] = field(default_factory=list)
    probes: list[tuple[float, int, str]] = field(default_factory=list)
    queue: list[tuple[float, int, int]] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)
    stop: threading.Event = field(default_factory=threading.Event)

    def now(self) -> float:
        return time.monotonic() - self.t0


def traffic(rec: Recorder, session: Session, asset_ids: list[str]) -> None:
    while not rec.stop.is_set():
        if random.random() < 0.5:
            status, _ = session.call("GET", "/api/v1/assets?limit=5")
        else:
            status, _ = session.call("GET", f"/api/v1/assets/{random.choice(asset_ids)}")
        with rec.lock:
            rec.requests.append((rec.now(), session.name, status))
        time.sleep(0.05)


def probe(rec: Recorder) -> None:
    while not rec.stop.is_set():
        status, body = http("GET", "/health/ready", timeout=3)
        mode = body.get("mode", "?") if isinstance(body, dict) else "unreachable"
        with rec.lock:
            rec.probes.append((rec.now(), status, mode))
        time.sleep(0.2)


def backlog(rec: Recorder) -> None:
    while not rec.stop.is_set():
        try:
            queued = sum(int(compose("exec", "-T", "redis-broker", "redis-cli", "LLEN", q).strip() or 0)
                         for q in ("media", "media-large"))
        except Exception:
            queued = -1  # broker down
        try:
            pending = int(sql("select count(*) from outbox_events where status = 'pending'")[0][0])
        except Exception:
            pending = -1  # database down
        with rec.lock:
            rec.queue.append((rec.now(), queued, pending))
        time.sleep(1.0)


def submit(rec: Recorder, session: Session, asset_ids: list[str], phase: str, accepted: dict, refused: dict) -> None:
    for asset_id in random.sample(asset_ids, JOBS_PER_PHASE):
        status, body = session.call("POST", "/api/v1/pipeline-executions",
                                    {"source_asset_id": asset_id, "pipeline_type": "integrity_check",
                                     "name": f"chaos {phase}"})
        if status == 202 and isinstance(body, dict):
            accepted[body["id"]] = (session.name, phase, rec.now())
        else:  # 503 while a dependency is down is the documented fail-fast; 429 is admission control
            code = body.get("code") if isinstance(body, dict) else None
            refused.setdefault(phase, []).append(f"{status}:{code}" if code else str(status))


FAULTS = {
    "postgres-outage": (("stop", "postgres"), ("start", "postgres")),
    "postgres-freeze": (("pause", "postgres"), ("unpause", "postgres")),
    "pgbouncer-restart": (("stop", "pgbouncer"), ("start", "pgbouncer")),
    "redis-broker-outage": (("stop", "redis-broker"), ("start", "redis-broker")),
    "redis-cache-outage": (("stop", "redis-cache"), ("start", "redis-cache")),
}


def pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, int(q * len(ordered)))], 3)


def run(scenario: str, sessions: dict[str, Session], assets: dict[str, list[str]]) -> dict:
    inject, heal = FAULTS[scenario]
    rec = Recorder(t0=time.monotonic())
    accepted: dict[str, tuple[str, str, float]] = {}
    refused: dict[str, list[str]] = {}
    workers = [threading.Thread(target=probe, args=(rec,), daemon=True),
               threading.Thread(target=backlog, args=(rec,), daemon=True)]
    for name, session in sessions.items():
        workers += [threading.Thread(target=traffic, args=(rec, session, assets[name]), daemon=True)
                    for _ in range(TRAFFIC_THREADS_PER_TENANT)]
    for worker in workers:
        worker.start()

    time.sleep(5)
    for name, session in sessions.items():
        submit(rec, session, assets[name], "before", accepted, refused)
    fault_start = rec.now()
    compose(*inject)
    time.sleep(2)
    for name, session in sessions.items():
        submit(rec, session, assets[name], "during", accepted, refused)
    time.sleep(max(0, HOLD_SECONDS - (rec.now() - fault_start)))
    fault_end = rec.now()
    compose(*heal)
    compose("up", "-d", "--wait", inject[1], check=False)

    # recovery: ready again, then 5 s without a failed request
    recovered_at = None
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline and recovered_at is None:
        time.sleep(0.5)
        with rec.lock:
            ready = [p for p in rec.probes if p[0] > fault_end and p[1] == 200 and p[2] == "normal"]
            if not ready:
                continue
            since = ready[0][0]
            later = [r for r in rec.requests if r[0] >= since]
            bad = [r for r in later if r[2] >= 500 or r[2] == 0]
            if bad:
                since = bad[-1][0]
            if rec.now() - since >= 5 and all(r[2] < 500 and r[2] != 0 for r in rec.requests if r[0] >= since):
                recovered_at = since
    for name, session in sessions.items():
        submit(rec, session, assets[name], "after", accepted, refused)

    # settle: every accepted execution terminal
    ids = list(accepted)
    settle_deadline = time.monotonic() + SETTLE_TIMEOUT
    statuses: dict[str, str] = {}
    while time.monotonic() < settle_deadline:
        rows = sql("select id, status from pipeline_executions where id in ("
                   + ",".join(f"'{i}'" for i in ids) + ")")
        statuses = {r[0]: r[1] for r in rows}
        if all(s in ("completed", "failed", "cancelled", "dead_lettered") for s in statuses.values()) \
                and len(statuses) == len(ids):
            break
        time.sleep(2)
    settled_at = rec.now()
    time.sleep(3)
    rec.stop.set()

    id_list = ",".join(f"'{i}'" for i in ids)
    completed_events = sql(f"select execution_id, count(*) from job_events where execution_id in ({id_list}) "
                           "and event_type = 'pipeline.completed' group by 1")
    duplicates = sorted(r[0] for r in completed_events if int(r[1]) > 1)
    windows = sql(f"select e.id, t.name, extract(epoch from e.started_at), extract(epoch from e.completed_at), "
                  f"q.max_concurrent_jobs from pipeline_executions e join tenants t on t.id = e.tenant_id "
                  f"join tenant_quotas q on q.tenant_id = e.tenant_id where e.id in ({id_list})")
    over_cap = {}
    for tenant in {w[1] for w in windows}:
        spans = [(float(w[2]), float(w[3])) for w in windows if w[1] == tenant and w[2] and w[3]]
        cap = int(next(w[4] for w in windows if w[1] == tenant))
        peak = max((sum(1 for s, e in spans if s <= start < e) for start, _ in spans), default=0)
        over_cap[tenant] = {"peak_concurrent": peak, "max_concurrent_jobs": cap, "within_cap": peak <= cap}
    latency = sql(f"select t.name, extract(epoch from e.completed_at - e.created_at) from pipeline_executions e "
                  f"join tenants t on t.id = e.tenant_id where e.id in ({id_list}) and e.completed_at is not null")
    fairness = {}
    for tenant in {r[0] for r in latency}:
        values = [float(r[1]) for r in latency if r[0] == tenant]
        fairness[tenant] = {"completed": len(values), "p50_s": pct(values, 0.5), "max_s": round(max(values), 2)}

    def window(start: float, end: float) -> dict:
        rows = [r for r in rec.requests if start <= r[0] < end]
        failed = [r for r in rows if r[2] >= 500 or r[2] == 0]
        codes: dict[str, int] = {}
        for r in rows:
            codes[str(r[2])] = codes.get(str(r[2]), 0) + 1
        return {"requests": len(rows), "failed": len(failed),
                "error_rate": round(len(failed) / len(rows), 4) if rows else None, "status_codes": codes}

    detection = next((p[0] - fault_start for p in rec.probes
                      if p[0] >= fault_start and (p[1] != 200 or p[2] != "normal")), None)
    peak_queue = max((q[1] for q in rec.queue), default=0)
    peak_outbox = max((q[2] for q in rec.queue), default=0)
    drained = next((q[0] - fault_end for q in rec.queue if q[0] > fault_end and q[1] == 0 and q[2] == 0), None)
    terminal = {s: list(statuses.values()).count(s) for s in set(statuses.values())}
    return {
        "scenario": scenario,
        "fault": " / ".join(" ".join(step) for step in (inject, heal)),
        "hold_seconds": round(fault_end - fault_start, 1),
        "detection_s": round(detection, 2) if detection is not None else None,
        "recovery_s": round(recovered_at - fault_end, 2) if recovered_at is not None else None,
        "traffic": {"before": window(0, fault_start), "during": window(fault_start, fault_end),
                    "recovery": window(fault_end, recovered_at or rec.now()),
                    "after": window(recovered_at or rec.now(), settled_at)},
        "jobs": {"accepted": len(ids), "refused_by_phase": refused, "final_status": terminal,
                 "all_terminal": len(statuses) == len(ids) and all(
                     s in ("completed", "failed", "cancelled", "dead_lettered") for s in statuses.values()),
                 "duplicate_completions": duplicates,
                 "settle_s_after_heal": round(settled_at - fault_end, 1)},
        "concurrency": over_cap,
        "queue_backlog": {"peak_celery_queue": peak_queue, "peak_pending_outbox": peak_outbox,
                          "drained_s_after_heal": round(drained, 1) if drained is not None else None},
        "fairness": fairness,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("scenarios", nargs="*", default=list(FAULTS))
    parser.add_argument("--report", default="docs/evidence/chaos/chaos-report.json")
    options = parser.parse_args()
    sessions = {name: Session(name, *creds) for name, creds in TENANTS.items()}
    for session in sessions.values():
        session.login()
    assets = {}
    for name, session in sessions.items():
        status, body = session.call("GET", "/api/v1/assets?limit=100")
        items = body.get("items", []) if isinstance(body, dict) else []
        # tiny raw files: the measurement is about the platform, not FFmpeg throughput
        assets[name] = [a["id"] for a in items if a.get("asset_type") == "raw_file"
                        and a.get("status") == "available" and (a.get("size_bytes") or 0) < 1_000_000]
        if len(assets[name]) < JOBS_PER_PHASE:
            raise SystemExit(f"tenant {name} needs at least {JOBS_PER_PHASE} available raw files (run the k6 setup)")
    results = []
    for scenario in options.scenarios:
        print(f"[chaos] {scenario} ...", flush=True)
        result = run(scenario, sessions, assets)
        results.append(result)
        print(json.dumps({k: result[k] for k in ("scenario", "detection_s", "recovery_s")}
                         | {"during_error_rate": result["traffic"]["during"]["error_rate"],
                            "after_error_rate": result["traffic"]["after"]["error_rate"],
                            "duplicates": len(result["jobs"]["duplicate_completions"]),
                            "all_terminal": result["jobs"]["all_terminal"]}), flush=True)
        time.sleep(10)  # let the stack settle between scenarios
    report = {"generated_at": datetime.now(timezone.utc).isoformat(), "base_url": BASE,
              "hold_seconds": HOLD_SECONDS, "traffic_threads_per_tenant": TRAFFIC_THREADS_PER_TENANT,
              "jobs_per_phase_per_tenant": JOBS_PER_PHASE, "results": results}
    import os

    os.makedirs(os.path.dirname(options.report), exist_ok=True)
    with open(options.report, "w") as handle:
        json.dump(report, handle, indent=2)
    failed = [r["scenario"] for r in results
              if r["recovery_s"] is None or r["jobs"]["duplicate_completions"] or not r["jobs"]["all_terminal"]
              or not all(c["within_cap"] for c in r["concurrency"].values())
              or (r["traffic"]["after"]["error_rate"] or 0) > 0]
    print(f"[chaos] report: {options.report}; failing scenarios: {failed or 'none'}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
