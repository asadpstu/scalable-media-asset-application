#!/bin/sh
# Authenticated OWASP ZAP API scan (passive + active) against the gateway.
#
# Signs in with SMAS_ADMIN_EMAIL / SMAS_ADMIN_PASSWORD, then lets ZAP send the
# bearer token on every request it makes. Use a dedicated, disposable workspace:
# the active scan deliberately sends destructive and malformed requests.
set -eu

: "${SMAS_ADMIN_EMAIL:?set SMAS_ADMIN_EMAIL (a disposable scan workspace admin)}"
: "${SMAS_ADMIN_PASSWORD:?set SMAS_ADMIN_PASSWORD}"
TARGET="${ZAP_TARGET:-http://api-gateway}"

TOKEN=$(python3 - "$TARGET" <<'PY'
import json, os, sys, time, urllib.error, urllib.request
body = json.dumps({"email": os.environ["SMAS_ADMIN_EMAIL"], "password": os.environ["SMAS_ADMIN_PASSWORD"]}).encode()
request = urllib.request.Request(f"{sys.argv[1]}/api/v1/auth/login", data=body, headers={"Content-Type": "application/json"})
for attempt in range(20):
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            print(json.load(response)["access_token"])
            break
    except urllib.error.HTTPError as error:
        # login throttling (e.g. right after the unauthenticated scan fuzzed /auth/login)
        if error.code != 429:
            raise
        wait = int(error.headers.get("Retry-After", "30"))
        print(f"login throttled, retrying in {wait}s", file=sys.stderr)
        time.sleep(wait)
else:
    sys.exit("login still throttled; try again later")
PY
)

# Native ZAP support for a fixed auth header on every request to the target.
export ZAP_AUTH_HEADER=Authorization
export ZAP_AUTH_HEADER_VALUE="Bearer ${TOKEN}"
export ZAP_AUTH_HEADER_SITE="${TARGET#http://}"

mkdir -p /zap/wrk/reports
# -I: report findings without failing the container; rules tuned in zap-rules.tsv
exec zap-api-scan.py -t "${TARGET}/openapi.json" -f openapi \
  -c /zap/wrk/zap-rules.tsv \
  -r reports/zap-authenticated.html -J reports/zap-authenticated.json -I
