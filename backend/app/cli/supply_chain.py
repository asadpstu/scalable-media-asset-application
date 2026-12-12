"""Release gates for container images: run by the release workflow and before any deploy.

``python -m app.cli supply-chain <check> <file> [options]``; exit code 0 = pass, 1 = policy violation.

check-manifests RENDERED.yaml [--allowed-registry ghcr.io/owner]
    Every image in rendered Kubernetes manifests must be pinned by an immutable
    ``@sha256:<64 hex>`` digest, come from an allowed registry, and not be a
    placeholder (``example``, ``REPLACE``, ``REGISTRY_NOT_CONFIGURED``, ``localhost``,
    ``:latest``, no registry at all).
check-vulns TRIVY.json [--max-high-fixable 0] [--exceptions EXCEPTIONS.json]
    No CRITICAL vulnerability at all, and at most N HIGH ones that have a fixed version.
    HIGH findings without any fix are reported but allowed: there is nothing to upgrade to.
    A reviewed exception can accept one finding (exact CVE and package) only while no fix
    exists; it needs a reason, a mitigation and an expiry at most 90 days ahead. Expired or
    malformed exceptions fail the gate; one whose finding has a fix no longer applies.
check-workflows WORKFLOW.yml [WORKFLOW.yml ...]
    Every third-party action is pinned to a full 40-character commit SHA (tags can be
    moved), every workflow declares top-level ``permissions`` (least privilege), and no
    step enables shell tracing (``set -x``) that would echo secrets into logs.
check-sbom SBOM.spdx.json [--min-packages 20]
    The SBOM must be SPDX 2.x JSON with a document name and at least N packages, so an
    empty or truncated SBOM can never be attested.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from datetime import date, timedelta

DIGEST = re.compile(r"@sha256:[0-9a-f]{64}$")
PLACEHOLDERS = ("example", "replace", "registry_not_configured", "changeme", "placeholder", "localhost", "127.0.0.1")
IMAGE_LINE = re.compile(r"^\s*(?:-\s*)?image:\s*['\"]?([^'\"\s#]+)", re.MULTILINE)
# Third-party images the platform runs as-is; still must be digest-pinned in production.
DEFAULT_ALLOWED = ("ghcr.io/", "docker.io/edoburu/pgbouncer", "edoburu/pgbouncer")


@dataclass
class Result:
    violations: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.violations


def check_manifests(text: str, allowed: tuple[str, ...] = DEFAULT_ALLOWED) -> Result:
    result = Result()
    images = IMAGE_LINE.findall(text)
    if not images:
        result.violations.append("no container images found in the rendered manifests")
    for image in sorted(set(images)):
        lowered = image.lower()
        if any(marker in lowered for marker in PLACEHOLDERS):
            result.violations.append(f"{image}: placeholder image")
        if not DIGEST.search(image):
            result.violations.append(f"{image}: not pinned by an immutable @sha256 digest")
        if lowered.split("@")[0].endswith(":latest"):
            result.violations.append(f"{image}: uses the mutable 'latest' tag")
        name = image.split("@")[0]
        if "/" not in name or "." not in name.split("/")[0] and not name.startswith(allowed):
            result.violations.append(f"{image}: no explicit registry")
        elif not name.startswith(allowed):
            result.violations.append(f"{image}: registry is not in the allow-list {list(allowed)}")
    return result


MAX_EXCEPTION_DAYS = 90
EXCEPTION_FIELDS = ("id", "package", "reason", "mitigation", "expires")


def load_exceptions(document: dict, today: date, result: Result) -> dict[tuple[str, str], dict]:
    """Validate reviewed exceptions; invalid or expired ones become violations, never waivers."""
    accepted: dict[tuple[str, str], dict] = {}
    entries = document.get("exceptions")
    if not isinstance(entries, list):
        result.violations.append("exceptions file: top-level 'exceptions' must be a list")
        return accepted
    for number, entry in enumerate(entries, start=1):
        label = f"exception #{number}"
        if not isinstance(entry, dict):
            result.violations.append(f"{label}: must be an object")
            continue
        missing = [name for name in EXCEPTION_FIELDS if not str(entry.get(name) or "").strip()]
        if missing:
            result.violations.append(f"{label}: missing {', '.join(missing)}")
            continue
        label = f"exception {entry['id']} ({entry['package']})"
        try:
            expires = date.fromisoformat(str(entry["expires"]))
        except ValueError:
            result.violations.append(f"{label}: expires must be a YYYY-MM-DD date")
            continue
        if expires < today:
            result.violations.append(f"{label}: expired on {expires}; re-review it or remove it")
            continue
        if expires > today + timedelta(days=MAX_EXCEPTION_DAYS):
            result.violations.append(f"{label}: expires {expires}, more than {MAX_EXCEPTION_DAYS} days ahead")
            continue
        accepted[(str(entry["id"]), str(entry["package"]))] = entry
    return accepted


def check_vulns(report: dict, max_high_fixable: int = 0, exceptions: dict | None = None,
                today: date | None = None) -> Result:
    result = Result()
    accepted = load_exceptions(exceptions, today or date.today(), result) if exceptions is not None else {}
    used: set[tuple[str, str]] = set()
    critical: list[str] = []
    high_fixable: list[str] = []
    high_unfixed: list[str] = []
    for target in report.get("Results") or []:
        for vuln in target.get("Vulnerabilities") or []:
            ident = f"{vuln.get('VulnerabilityID')} in {vuln.get('PkgName')} {vuln.get('InstalledVersion')}"
            severity = (vuln.get("Severity") or "").upper()
            key = (str(vuln.get("VulnerabilityID")), str(vuln.get("PkgName")))
            if key in accepted and severity in {"CRITICAL", "HIGH"}:
                used.add(key)
                if not vuln.get("FixedVersion"):
                    result.notes.append(f"{severity}, accepted until {accepted[key]['expires']}: {ident}")
                    continue
                result.violations.append(f"{severity}: {ident} has a fix ({vuln.get('FixedVersion')}); "
                                         "upgrade instead of keeping the exception")
                continue
            if severity == "CRITICAL":
                critical.append(ident)
            elif severity == "HIGH":
                (high_fixable if vuln.get("FixedVersion") else high_unfixed).append(ident)
    for ident in critical:
        result.violations.append(f"CRITICAL: {ident}")
    if len(high_fixable) > max_high_fixable:
        result.violations.extend(f"HIGH with a fix available: {ident}" for ident in high_fixable)
    result.notes.extend(f"HIGH, no fix released yet: {ident}" for ident in high_unfixed)
    result.notes.extend(f"exception {cve} ({package}) matched nothing; remove it"
                        for cve, package in sorted(set(accepted) - used))
    if "Results" not in report:
        result.violations.append("not a Trivy JSON report (no Results)")
    return result


def check_sbom(sbom: dict, min_packages: int = 20) -> Result:
    result = Result()
    version = str(sbom.get("spdxVersion", ""))
    if not version.startswith("SPDX-2."):
        result.violations.append(f"not an SPDX 2.x document (spdxVersion={version or 'missing'})")
    if not sbom.get("name"):
        result.violations.append("SBOM has no document name")
    packages = sbom.get("packages") or []
    if len(packages) < min_packages:
        result.violations.append(f"SBOM lists {len(packages)} packages, fewer than the expected {min_packages}")
    result.notes.append(f"{len(packages)} packages")
    return result


USES = re.compile(r"^\s*(?:-\s*)?uses:\s*['\"]?([^'\"\s#]+)", re.MULTILINE)
PINNED = re.compile(r"@[0-9a-f]{40}$")


def check_workflow(text: str, name: str = "workflow") -> Result:
    result = Result()
    for action in USES.findall(text):
        if action.startswith("./") or action.startswith("docker://") and DIGEST.search(action):
            continue
        if not PINNED.search(action):
            result.violations.append(f"{name}: {action} is not pinned to a commit SHA")
    if not re.search(r"^permissions:", text, re.MULTILINE):
        result.violations.append(f"{name}: no top-level permissions block (defaults are too broad)")
    if re.search(r"^permissions:\s*write-all", text, re.MULTILINE):
        result.violations.append(f"{name}: permissions: write-all")
    if re.search(r"set -[a-wyz]*x", text):
        result.violations.append(f"{name}: shell tracing (set -x) can print secrets")
    return result


def main(args: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli supply-chain")
    parser.add_argument("check", choices=["check-manifests", "check-vulns", "check-sbom", "check-workflows"])
    parser.add_argument("path", nargs="+")
    parser.add_argument("--allowed-registry", action="append", default=[])
    parser.add_argument("--max-high-fixable", type=int, default=0)
    parser.add_argument("--min-packages", type=int, default=20)
    parser.add_argument("--exceptions", help="reviewed vulnerability exceptions (JSON)")
    options = parser.parse_args(args)
    contents = []
    for path in options.path:
        with open(path, encoding="utf-8") as handle:
            contents.append(handle.read())
    content = contents[0]
    if options.check == "check-workflows":
        result = Result()
        for path, text in zip(options.path, contents, strict=True):
            one = check_workflow(text, path)
            result.violations.extend(one.violations)
    elif options.check == "check-manifests":
        allowed = tuple(options.allowed_registry) or DEFAULT_ALLOWED
        result = check_manifests(content, allowed)
    elif options.check == "check-vulns":
        exceptions = None
        if options.exceptions:
            with open(options.exceptions, encoding="utf-8") as handle:
                exceptions = json.load(handle)
        result = check_vulns(json.loads(content), options.max_high_fixable, exceptions)
    else:
        result = check_sbom(json.loads(content), options.min_packages)
    for note in result.notes:
        print(f"[supply-chain] note: {note}")
    for violation in result.violations:
        print(f"[supply-chain] VIOLATION: {violation}", file=sys.stderr)
    print(f"[supply-chain] {options.check}: {'PASS' if result.ok else 'FAIL'}")
    return 0 if result.ok else 1


if __name__ == "__main__":  # standalone: CI runs it without installing the backend
    sys.exit(main(sys.argv[1:]))
