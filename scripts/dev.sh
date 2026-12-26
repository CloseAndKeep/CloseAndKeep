#!/usr/bin/env bash
# Start the API and the web app together (macOS/Linux). Ctrl-C stops both.
# With Portless (installed by scripts/setup.sh) each checkout gets named URLs:
#   main checkout  http://closeandkeep.localhost:1355      API http://api.closeandkeep.localhost:1355
#   a worktree     http://<branch>.closeandkeep.localhost:1355 and http://api.<branch>.closeandkeep.localhost:1355
#                  (<branch> is the last part of the branch name, e.g. fix-ui for brandon/fix-ui)
# PORTLESS=0 scripts/dev.sh uses http://localhost:3000 and :8000 instead.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=use-node.sh
. "$ROOT/scripts/use-node.sh"

uvicorn='exec .venv/bin/python -m uvicorn app.main:app --reload --host 127.0.0.1 --port "$PORT"'
if [ "${PORTLESS:-}" != "0" ] && command -v portless >/dev/null; then
  # Portless shares one proxy per machine. Reuse a running one; otherwise start it
  # on plain HTTP port 1355, which needs no sudo (older Portless's default).
  portless proxy start --no-tls --port 1355 >/dev/null 2>&1 || true
  WEB_URL="$(cd "$ROOT/web" && portless get closeandkeep)"
  API_URL="$(cd "$ROOT/api" && portless get api.closeandkeep)"
  # Point the API and the web app at each other's URLs for this checkout.
  export WEB_BASE_URL="$WEB_URL" API_BASE_URL="$API_URL" CORS_ORIGINS="$WEB_URL" \
    NEXT_PUBLIC_API_BASE_URL="$API_URL"
  (cd "$ROOT/api" && exec portless run sh -c "$uvicorn") &
  api_pid=$!
  (cd "$ROOT/web" && exec portless run ./node_modules/.bin/next dev) &
  web_pid=$!
else
  WEB_URL="http://localhost:3000"
  API_URL="http://localhost:8000"
  (cd "$ROOT/api" && PORT=8000 exec sh -c "$uvicorn") &
  api_pid=$!
  (cd "$ROOT/web" && exec ./node_modules/.bin/next dev) &
  web_pid=$!
fi

trap 'kill "$api_pid" "$web_pid" 2>/dev/null; wait' INT TERM EXIT
printf '\nWeb: %s\nAPI: %s\n\n' "$WEB_URL" "$API_URL"
wait
