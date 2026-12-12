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
# 2. no bearer tokens, private keys or cloud keys in any packaged text file
if tr '\n' '\0' < "$list" | xargs -0 grep -IlE \
    'eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}|-----BEGIN [A-Z ]*PRIVATE KEY-----|AKIA[0-9A-Z]{16}' 2>/dev/null; then
  echo "refusing: file(s) above contain a token or key" >&2; fail=1
fi
[ "$fail" -eq 0 ] || exit 1

rm -f "$out"
tr '\n' '\0' < "$list" | xargs -0 zip -q -X "$out"
echo "wrote $out ($(wc -l < "$list" | tr -d ' ') files; .env and ignored files excluded)"
