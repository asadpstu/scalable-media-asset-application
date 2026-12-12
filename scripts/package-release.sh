#!/bin/sh
# Build a shareable source archive from exactly the files git would publish
# (tracked + untracked-but-not-ignored), so .env, node_modules, build output and
# local data can never be included. Refuses to finish if anything secret-looking
# slipped in. Usage: scripts/package-release.sh [output.zip]
set -eu
cd "$(dirname "$0")/.."
out="${1:-dist/scalable-media-asset-server-src.zip}"
mkdir -p "$(dirname "$out")"
list="$(mktemp)"
trap 'rm -f "$list"' EXIT

git ls-files --cached --others --exclude-standard -z | tr '\0' '\n' | while IFS= read -r path; do
  [ -f "$path" ] && printf '%s\n' "$path"
done > "$list"

fail=0
# 1. no environment files other than the documented example
if grep -E '(^|/)\.env($|\.)' "$list" | grep -vE '(^|/)\.env\.example$'; then
  echo "refusing: environment file(s) above would be packaged" >&2; fail=1
fi
# 2. no bearer tokens, refresh tokens, private keys or cloud / SCM keys in any packaged text file
if tr '\n' '\0' < "$list" | xargs -0 grep -IlE \
    'eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}|rt1\.[0-9a-f-]{36}\.[0-9]+\.[A-Za-z0-9_-]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY-----|AKIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{40,}|xox[baprs]-[A-Za-z0-9-]{10,}' 2>/dev/null; then
  echo "refusing: file(s) above contain a token or key" >&2; fail=1
fi
# 3. no term from the owner's private deny-list (kept outside the package, one term per line)
denylist="${PACKAGE_DENYLIST:-docs/private/denylist.txt}"
if [ -f "$denylist" ]; then
  if tr '\n' '\0' < "$list" | xargs -0 grep -IliF -f "$denylist" 2>/dev/null; then
    echo "refusing: file(s) above contain a deny-listed term" >&2; fail=1
  fi
else
  echo "note: no deny-list at $denylist; skipping the term check"
fi
[ "$fail" -eq 0 ] || exit 1

# 4. gitleaks over exactly the files being packaged (its full rule set, incl. entropy)
stage="$(mktemp -d)"
trap 'rm -f "$list"; rm -rf "$stage"' EXIT
tr '\n' '\0' < "$list" | xargs -0 -I{} sh -c 'mkdir -p "$1/$(dirname "$2")" && cp "$2" "$1/$2"' _ "$stage" {}
if command -v docker > /dev/null 2>&1 && docker info > /dev/null 2>&1; then
  cp .gitleaksignore "$stage/.gitleaksignore" 2>/dev/null || true
  if ! docker run --rm -v "$stage:/pkg:ro" -w /pkg ghcr.io/gitleaks/gitleaks:v8.30.1 dir . --redact --no-banner \
      --gitleaks-ignore-path .gitleaksignore > /dev/null 2>&1; then
    docker run --rm -v "$stage:/pkg:ro" -w /pkg ghcr.io/gitleaks/gitleaks:v8.30.1 dir . --redact --no-banner -v \
      --gitleaks-ignore-path .gitleaksignore 2>&1 | grep -E "^(Finding|File|RuleID|Line)" >&2 || true
    echo "refusing: gitleaks found secrets in the package" >&2; exit 1
  fi
  echo "gitleaks: no secrets in $(wc -l < "$list" | tr -d ' ') files"
elif [ "${REQUIRE_GITLEAKS:-0}" = "1" ]; then
  echo "refusing: REQUIRE_GITLEAKS=1 but docker is not available" >&2; exit 1
else
  echo "note: docker unavailable; gitleaks skipped (set REQUIRE_GITLEAKS=1 to make this fatal)"
fi

rm -f "$out"
tr '\n' '\0' < "$list" | xargs -0 zip -q -X "$out"
echo "wrote $out ($(wc -l < "$list" | tr -d ' ') files; .env and ignored files excluded)"
