#!/usr/bin/env bash
# Get a fresh checkout or git worktree ready to run (macOS/Linux):
# env files, Python and web packages, Portless, and a local SQLite database
# with a dev user. Safe to run again. Then start everything with scripts/dev.sh.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PORTLESS_VERSION="0.19.0"
step() { printf '\n==> %s\n' "$1"; }

step "Env files"
"$ROOT/scripts/copy-local-env.sh"

step "Python packages (api/.venv)"
cd "$ROOT/api"
if command -v uv >/dev/null; then
  [ -x .venv/bin/python ] || uv venv --quiet --python 3.12 .venv
  uv pip install --quiet --python .venv/bin/python -r requirements-dev.txt
else
  [ -x .venv/bin/python ] || python3 -m venv .venv
  .venv/bin/pip install --quiet -r requirements-dev.txt
fi
echo "ok"

step "Node"
# shellcheck source=use-node.sh
. "$ROOT/scripts/use-node.sh"
node -v

step "Web packages (web/node_modules)"
cd "$ROOT/web"
stamp="node_modules/.setup-package-lock.json"
if [ -f "$stamp" ] && cmp -s package-lock.json "$stamp"; then
  echo "up to date"
else
  # In a worktree, clone the main checkout's packages when its lockfile matches:
  # an APFS/reflink copy takes seconds instead of a full npm ci.
  main="$(git -C "$ROOT" worktree list --porcelain | awk 'NR==1 {print $2}')"
  if [ "$main" != "$ROOT" ] && [ ! -e node_modules ] && [ -d "$main/web/node_modules" ] \
    && cmp -s package-lock.json "$main/web/package-lock.json" \
    && { cp -cR "$main/web/node_modules" node_modules 2>/dev/null \
      || cp -R --reflink=auto "$main/web/node_modules" node_modules 2>/dev/null; }; then
    echo "copied from $main/web"
  else
    rm -rf node_modules
    npm ci --no-audit --no-fund --loglevel=error
  fi
  cp package-lock.json "$stamp"
fi

step "Portless $PORTLESS_VERSION"
if [ "$(portless --version 2>/dev/null)" != "$PORTLESS_VERSION" ]; then
  npm install -g --no-audit --no-fund --loglevel=error "portless@$PORTLESS_VERSION"
fi
portless --version

step "Database"
cd "$ROOT/api"
db_url="$(.venv/bin/python -c 'from app.db import database_url; print(database_url)')"
case "$db_url" in
  sqlite*)
    .venv/bin/python -m alembic upgrade head 2>&1 | grep -v '^INFO' || true
    .venv/bin/python -m app.dev_seed
    ;;
  *) echo "skipped: DATABASE_URL is not a local SQLite database" ;;
esac

printf '\nDone. Start the app with scripts/dev.sh\n'
