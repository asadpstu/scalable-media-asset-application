#!/usr/bin/env bash
# End-to-end suite against the running compose stack (docker compose up -d first).
#
#   e2e/run.sh                      # all specs
#   e2e/run.sh tests/auth.spec.ts   # one spec
#
# Optional: E2E_ADMIN_EMAIL / E2E_ADMIN_PASSWORD (platform admin) -> two fresh
# workspaces per run and the administration specs; E2E_TENANT_{A,B}_{EMAIL,PASSWORD}
# to choose the tenants otherwise. Reports: e2e/playwright-report, e2e/test-results
# (JUnit, plus trace/screenshot/video for every failure).
#
# A run signs in 7 times. The server allows 10 sign-ins per 5 minutes per address (a
# brute-force control the suite does not bypass), so leave 5 minutes between runs.
set -euo pipefail
cd "$(dirname "$0")"
PROJECT="${COMPOSE_PROJECT_NAME:-scalable-media-asset-server}"
FRONTEND="$(docker compose -p "$PROJECT" -f ../docker-compose.yml ps -q frontend)"
[ -n "$FRONTEND" ] || { echo "the console container is not running: docker compose up -d" >&2; exit 2; }
NETWORK="$(docker inspect "$FRONTEND" --format '{{range $name, $_ := .NetworkSettings.Networks}}{{$name}}{{end}}')"
IMAGE="mcr.microsoft.com/playwright:v1.66.0-noble"

# A real 3-second H.264 clip for the processing specs, made with the backend image's FFmpeg.
mkdir -p .fixtures
if [ ! -s .fixtures/sample.mp4 ]; then
  docker run --rm -v "$PWD/.fixtures:/out" --entrypoint ffmpeg "${BACKEND_IMAGE:-scalable-media-asset-server/backend:local}" \
    -loglevel error -f lavfi -i testsrc=duration=3:size=320x240:rate=10 -pix_fmt yuv420p -c:v libx264 -y /out/sample.mp4
fi

# On the compose network; global setup relays localhost:3000 and :9000 to the services.
docker run --rm --ipc=host --network "$NETWORK" \
  -v "$PWD:/e2e" -v smas-e2e-node-modules:/e2e/node_modules -w /e2e \
  -e E2E_ADMIN_EMAIL -e E2E_ADMIN_PASSWORD \
  -e E2E_TENANT_A_EMAIL -e E2E_TENANT_A_PASSWORD -e E2E_TENANT_B_EMAIL -e E2E_TENANT_B_PASSWORD \
  -e CI=1 \
  "$IMAGE" sh -c 'npm ci --no-audit --no-fund --loglevel=error && npx playwright test "$@"' -- "$@"
