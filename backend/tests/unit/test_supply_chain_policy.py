"""Release gates: placeholder and undigested images, vulnerability policy and exceptions, SBOM sanity."""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from app.cli.supply_chain import (
    Result,
    check_manifests,
    check_sbom,
    check_vulns,
    check_workflow,
    load_exceptions,
    main,
)

DIGEST = "sha256:" + "a" * 64
GOOD = f"""
apiVersion: apps/v1
kind: Deployment
spec:
  template:
    spec:
      containers:
        - name: api
          image: ghcr.io/acme/scalable-media-asset-server@{DIGEST}
      initContainers:
        - image: "docker.io/edoburu/pgbouncer@{DIGEST}"
"""


def test_digest_pinned_images_from_allowed_registries_pass() -> None:
    assert check_manifests(GOOD, ("ghcr.io/acme/", "docker.io/edoburu/")).ok


@pytest.mark.parametrize("image, reason", [
    ("ghcr.io/example/scalable-media-asset-server:4.0.0", "placeholder"),
    (f"REGISTRY_NOT_CONFIGURED/scalable-media-asset-server@{DIGEST}", "placeholder"),
    ("ghcr.io/acme/scalable-media-asset-server:4.0.0", "digest"),
    ("ghcr.io/acme/scalable-media-asset-server:latest", "latest"),
    (f"ghcr.io/acme/app@sha256:{'a' * 63}", "digest"),
    (f"quay.io/someone/app@{DIGEST}", "allow-list"),
    (f"scalable-media-asset-server@{DIGEST}", "registry"),
])
def test_violations_are_rejected(image: str, reason: str) -> None:
    result = check_manifests(f"      containers:\n        - image: {image}\n", ("ghcr.io/acme/",))
    assert not result.ok and any(reason in v for v in result.violations), result.violations


def test_one_bad_image_fails_the_whole_render() -> None:
    mixed = GOOD + "        - image: ghcr.io/acme/worker:1.0\n"
    assert not check_manifests(mixed, ("ghcr.io/acme/", "docker.io/edoburu/")).ok


def test_empty_render_is_rejected() -> None:
    assert not check_manifests("kind: ConfigMap\n").ok


def _trivy(*vulns: dict) -> dict:
    return {"Results": [{"Target": "img", "Vulnerabilities": list(vulns)}]}


def test_vulnerability_policy() -> None:
    clean = _trivy({"VulnerabilityID": "CVE-1", "PkgName": "x", "Severity": "MEDIUM", "FixedVersion": "2"})
    assert check_vulns(clean).ok
    critical = _trivy({"VulnerabilityID": "CVE-2", "PkgName": "openssl", "Severity": "CRITICAL"})
    assert not check_vulns(critical).ok
    high_fix = _trivy({"VulnerabilityID": "CVE-3", "PkgName": "y", "Severity": "HIGH", "FixedVersion": "1.2"})
    assert not check_vulns(high_fix).ok and check_vulns(high_fix, max_high_fixable=1).ok
    high_unfixed = _trivy({"VulnerabilityID": "CVE-4", "PkgName": "z", "Severity": "HIGH", "FixedVersion": ""})
    result = check_vulns(high_unfixed)
    assert result.ok and result.notes, "unfixable HIGH findings are reported, not hidden"
    assert not check_vulns({"SchemaVersion": 2}).ok, "a non-report must not pass as clean"
    assert check_vulns({"Results": []}).ok


def test_sbom_policy() -> None:
    packages = [{"name": f"p{i}", "SPDXID": f"SPDXRef-{i}"} for i in range(30)]
    assert check_sbom({"spdxVersion": "SPDX-2.3", "name": "img", "packages": packages}).ok
    assert not check_sbom({"spdxVersion": "SPDX-2.3", "name": "img", "packages": packages[:3]}).ok
    assert not check_sbom({"bomFormat": "CycloneDX", "packages": packages}).ok
    assert not check_sbom({"spdxVersion": "SPDX-2.3", "packages": packages}).ok


def test_cli_exit_codes_fail_the_pipeline(tmp_path) -> None:
    good, bad = tmp_path / "good.yaml", tmp_path / "bad.yaml"
    good.write_text(GOOD)
    bad.write_text("        - image: ghcr.io/example/scalable-media-asset-server:4.0.0\n")
    assert main(["check-manifests", str(good), "--allowed-registry", "ghcr.io/acme/",
                 "--allowed-registry", "docker.io/edoburu/"]) == 0
    assert main(["check-manifests", str(bad)]) == 1
    report = tmp_path / "trivy.json"
    report.write_text(json.dumps(_trivy({"VulnerabilityID": "CVE-9", "PkgName": "a", "Severity": "CRITICAL"})))
    assert main(["check-vulns", str(report)]) == 1


SHA = "0123456789abcdef0123456789abcdef01234567"


def test_workflow_policy() -> None:
    good = f"permissions:\n  contents: read\njobs:\n  a:\n    steps:\n      - uses: actions/checkout@{SHA} # v7\n      - uses: ./local\n"
    assert check_workflow(good).ok
    assert not check_workflow(good.replace(f"@{SHA}", "@v4")).ok, "tags can be re-pointed"
    assert not check_workflow(good.replace("permissions:\n  contents: read\n", "")).ok
    assert not check_workflow("permissions: write-all\n").ok
    assert not check_workflow(good + "      - run: |\n          set -eux\n").ok



# --- reviewed vulnerability exceptions -------------------------------------------------------
TODAY = date(2026, 12, 13)
UNFIXED_CRITICAL = {"VulnerabilityID": "CVE-9", "PkgName": "libfoo", "InstalledVersion": "1", "Severity": "CRITICAL"}


def _exception(**overrides: str) -> dict:
    entry = {"id": "CVE-9", "package": "libfoo", "reason": "no fix yet", "mitigation": "unreachable",
             "expires": "2027-01-12"}
    entry.update(overrides)
    return {"exceptions": [entry]}


def test_exception_accepts_an_unfixed_finding_and_says_so() -> None:
    result = check_vulns(_trivy(UNFIXED_CRITICAL), exceptions=_exception(), today=TODAY)
    assert result.ok
    assert any("accepted until 2027-01-12" in note for note in result.notes), "an exception is never silent"


def test_exception_stops_applying_once_a_fix_is_released() -> None:
    fixed = {**UNFIXED_CRITICAL, "FixedVersion": "2"}
    result = check_vulns(_trivy(fixed), exceptions=_exception(), today=TODAY)
    assert not result.ok and "upgrade instead" in result.violations[0]


def test_exception_matches_only_the_exact_cve_and_package() -> None:
    other_package = {**UNFIXED_CRITICAL, "PkgName": "libbar"}
    assert not check_vulns(_trivy(other_package), exceptions=_exception(), today=TODAY).ok
    other_cve = {**UNFIXED_CRITICAL, "VulnerabilityID": "CVE-10"}
    assert not check_vulns(_trivy(other_cve), exceptions=_exception(), today=TODAY).ok


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"expires": "2026-12-12"}, "expired"),
        ({"expires": "2027-06-01"}, "more than 90 days"),
        ({"expires": "next month"}, "YYYY-MM-DD"),
        ({"reason": ""}, "missing reason"),
        ({"mitigation": " "}, "missing mitigation"),
    ],
)
def test_invalid_or_expired_exceptions_fail_the_gate(overrides: dict, message: str) -> None:
    result = check_vulns(_trivy(UNFIXED_CRITICAL), exceptions=_exception(**overrides), today=TODAY)
    assert not result.ok
    assert any(message in violation for violation in result.violations), result.violations


def test_unused_exception_is_reported_for_removal() -> None:
    result = check_vulns(_trivy(), exceptions=_exception(), today=TODAY)
    assert result.ok and any("matched nothing" in note for note in result.notes)


def test_malformed_exceptions_document_fails() -> None:
    assert not check_vulns(_trivy(), exceptions={"exceptions": "CVE-9"}, today=TODAY).ok


def test_cli_applies_the_exceptions_file(tmp_path) -> None:
    report, exceptions = tmp_path / "trivy.json", tmp_path / "exceptions.json"
    report.write_text(json.dumps(_trivy(UNFIXED_CRITICAL)))
    exceptions.write_text(json.dumps(_exception(expires=date.today().isoformat())))
    assert main(["check-vulns", str(report)]) == 1
    assert main(["check-vulns", str(report), "--exceptions", str(exceptions)]) == 0


def test_the_repository_exceptions_file_is_well_formed() -> None:
    document = json.loads((Path(__file__).parents[2] / "security" / "vulnerability-exceptions.json").read_text())
    entries = document["exceptions"]
    assert entries, "delete the file rather than leave it empty"
    earliest = min(date.fromisoformat(entry["expires"]) for entry in entries)
    result = Result()
    assert len(load_exceptions(document, earliest, result)) == len(entries), result.violations
