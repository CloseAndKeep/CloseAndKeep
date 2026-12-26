#!/usr/bin/env bash
# Start the API and the web app together (macOS/Linux). Ctrl-C stops both.
# With Portless (installed by scripts/setup.sh) each checkout gets named URLs:
#   main checkout  http://closeandkeep.localhost:1356      API http://api.closeandkeep.localhost:1356
#   a worktree     http://<branch>.closeandkeep.localhost:1356 and http://api.<branch>.closeandkeep.localhost:1356
#                  (<branch> is the last part of the branch name, e.g. fix-ui for brandon/fix-ui;
#                  also used in a separate clone, so two clones don't claim the same URLs)
# PORTLESS=0 scripts/dev.sh uses http://localhost:3000 and :8000 instead.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=use-node.sh
. "$ROOT/scripts/use-node.sh"

uvicorn='exec .venv/bin/python -m uvicorn app.main:app --reload --host 127.0.0.1 --port "$PORT"'
if [ "${PORTLESS:-}" != "0" ] && command -v portless >/dev/null; then
  # Our own proxy and state folder, so a proxy from another project's Portless
  # version can't serve stale routes. Plain HTTP on 1356 needs no sudo.
  # https://portless.sh/configuration#environment-variables
  export PORTLESS_STATE_DIR="$HOME/.portless-closeandkeep" PORTLESS_PORT=1356 PORTLESS_HTTPS=0
  portless proxy start >/dev/null 2>&1 || true
  # Portless prefixes linked git worktrees with the branch; do the same in a plain
  # clone. Off main/master and a detached HEAD there is no prefix.
  if [ -z "${PORTLESS_PREFIX+x}" ]; then
    branch="$(git -C "$ROOT" branch --show-current 2>/dev/null || true)"
    case "$branch" in
      "" | main | master) PORTLESS_PREFIX="" ;;
      *) PORTLESS_PREFIX="$(printf '%s' "${branch##*/}" | tr 'A-Z' 'a-z' | tr -c 'a-z0-9\n' '-')" ;;
    esac
    export PORTLESS_PREFIX
  fi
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
  for port in 3000 8000; do
    if lsof -nP -iTCP:"$port" -sTCP:LISTEN >/dev/null 2>&1; then
      echo "Port $port is already in use (another checkout's servers?). Stop it or run with Portless." >&2
      exit 1
    fi
  done
  (cd "$ROOT/api" && PORT=8000 exec sh -c "$uvicorn") &
  api_pid=$!
  (cd "$ROOT/web" && exec ./node_modules/.bin/next dev) &
  web_pid=$!
fi

trap 'kill "$api_pid" "$web_pid" 2>/dev/null; wait' INT TERM EXIT
printf '\nWeb: %s\nAPI: %s\n\n' "$WEB_URL" "$API_URL"
# Stop both when either one exits (bash 3.2 has no `wait -n`).
while kill -0 "$api_pid" 2>/dev/null && kill -0 "$web_pid" 2>/dev/null; do sleep 1; done
