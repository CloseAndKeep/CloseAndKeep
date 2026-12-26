#!/usr/bin/env bash
# Copy local env files into this checkout from one folder outside the repo, so
# every git worktree gets the same keys without committing them.
#
#   scripts/copy-local-env.sh          copy the shared files into api/.env and web/.env.local
#   scripts/copy-local-env.sh --force  same, replacing files that already exist
#   scripts/copy-local-env.sh --save   copy this checkout's files into the shared folder
#
# The shared folder is $CLOSEANDKEEP_ENV_DIR, or ~/.config/closeandkeep by default.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ENV_DIR="${CLOSEANDKEEP_ENV_DIR:-$HOME/.config/closeandkeep}"

# shared file name -> path in the checkout
FILES=(
  "api.env:api/.env"
  "web.env.local:web/.env.local"
)

mode="copy"
case "${1:-}" in
  "") ;;
  --force) mode="force" ;;
  --save) mode="save" ;;
  *)
    echo "usage: $0 [--force | --save]" >&2
    exit 2
    ;;
esac

if [[ "$mode" == "save" ]]; then
  mkdir -p "$ENV_DIR"
  chmod 700 "$ENV_DIR"
  for pair in "${FILES[@]}"; do
    shared="$ENV_DIR/${pair%%:*}"
    local_file="$ROOT/${pair#*:}"
    if [[ -f "$local_file" ]]; then
      cp "$local_file" "$shared"
      chmod 600 "$shared"
      echo "saved ${pair#*:} -> $shared"
    else
      echo "skipped ${pair#*:}: not found in this checkout"
    fi
  done
  exit 0
fi

for pair in "${FILES[@]}"; do
  shared="$ENV_DIR/${pair%%:*}"
  local_file="$ROOT/${pair#*:}"
  if [[ ! -f "$shared" ]]; then
    echo "skipped ${pair#*:}: $shared not found (run with --save from a checkout that has it, or copy the .env.example)"
  elif [[ -f "$local_file" && "$mode" != "force" ]]; then
    echo "kept ${pair#*:}: already exists (use --force to replace it)"
  else
    cp "$shared" "$local_file"
    chmod 600 "$local_file"
    echo "copied $shared -> ${pair#*:}"
  fi
done
