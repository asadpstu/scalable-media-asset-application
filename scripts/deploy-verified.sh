#!/bin/sh
# Deploy one image digest to one environment, only after verifying it.
#
#   IMAGE      registry/name, without tag or digest
#   DIGEST     sha256:<64 hex> produced by the release build
#   TARGET     development | production (an overlay under infrastructure/environments)
#   IDENTITY   regexp the Sigstore certificate identity must match (this repo's release workflow)
#   DEPLOY_ENABLED=true and KUBECONFIG_DATA (environment secret) to actually apply;
#   otherwise everything is verified and rendered, and the apply is skipped.
#
# Never traces commands (no set -x): the kubeconfig must not reach the log.
set -eu
cd "$(dirname "$0")/.."

case "$DIGEST" in sha256:????????????????????????????????????????????????????????????????) ;; *)
  echo "refusing: '$DIGEST' is not an immutable sha256 digest" >&2; exit 1 ;;
esac
case "$TARGET" in development|production) ;; *) echo "refusing: unknown target '$TARGET'" >&2; exit 1 ;; esac
ref="${IMAGE}@${DIGEST}"

echo "1/4 signature: keyless, issued to this repository's release workflow"
cosign verify "$ref" \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com \
  --certificate-identity-regexp "$IDENTITY" > /dev/null

echo "2/4 attestations: SLSA provenance and SBOM, signed for this repository"
gh attestation verify "oci://$ref" --repo "$GITHUB_REPOSITORY" > /dev/null
gh attestation verify "oci://$ref" --repo "$GITHUB_REPOSITORY" --predicate-type https://spdx.dev/Document/v2.3 > /dev/null

echo "3/4 render $TARGET with the verified digest and gate it"
work="$(mktemp -d "${RUNNER_TEMP:-/tmp}/release.XXXXXX")"
trap 'rm -rf "$work"' EXIT
mkdir -p "$work/infrastructure/release"
cp -R infrastructure/k8s infrastructure/environments "$work/infrastructure/"
cat > "$work/infrastructure/release/kustomization.yaml" <<EOF
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization
resources: [../environments/$TARGET]
images:
  - name: REGISTRY_NOT_CONFIGURED/scalable-media-asset-server
    newName: $IMAGE
    digest: $DIGEST
EOF
docker run --rm -v "$work/infrastructure:/i:ro" registry.k8s.io/kubectl:v1.33.0 kustomize /i/release > "$work/rendered.yaml"
python3 backend/app/cli/supply_chain.py check-manifests "$work/rendered.yaml" \
  --allowed-registry "${IMAGE%/*}/" --allowed-registry docker.io/edoburu/pgbouncer

if [ "${DEPLOY_ENABLED:-}" != "true" ] || [ -z "${KUBECONFIG_DATA:-}" ]; then
  echo "4/4 apply skipped: set DEPLOY_ENABLED=true and the KUBECONFIG secret on the '$TARGET' environment"
  exit 0
fi
echo "4/4 apply to $TARGET"
umask 077
printf '%s' "$KUBECONFIG_DATA" > "$work/kubeconfig"
docker run --rm -v "$work:/w:ro" -e KUBECONFIG=/w/kubeconfig registry.k8s.io/kubectl:v1.33.0 \
  apply --server-side -f /w/rendered.yaml
