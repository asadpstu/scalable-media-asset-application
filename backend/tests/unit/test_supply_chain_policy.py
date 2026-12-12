"""Release gates: placeholder and undigested images, vulnerability policy, SBOM sanity."""
from __future__ import annotations

import json

import pytest

from app.cli.supply_chain import check_manifests, check_sbom, check_vulns, check_workflow, main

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

