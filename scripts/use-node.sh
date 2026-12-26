# Sourced by setup.sh and dev.sh: switch this shell to Node 24 or later, which
# Portless needs. Uses nvm when the current node is older; installs Node 24
# through nvm if it is missing.
CAK_NODE_MAJOR=24
cak_node_major() { node -v 2>/dev/null | sed -E 's/^v([0-9]+).*/\1/'; }
if [ "$(cak_node_major || echo 0)" -lt "$CAK_NODE_MAJOR" ] 2>/dev/null || ! command -v node >/dev/null; then
  export NVM_DIR="${NVM_DIR:-$HOME/.nvm}"
  if [ -s "$NVM_DIR/nvm.sh" ]; then
    # shellcheck disable=SC1091
    . "$NVM_DIR/nvm.sh"
    nvm use "$CAK_NODE_MAJOR" >/dev/null 2>&1 || nvm install "$CAK_NODE_MAJOR" >/dev/null
  fi
fi
if [ "$(cak_node_major || echo 0)" -lt "$CAK_NODE_MAJOR" ] 2>/dev/null; then
  echo "Node $CAK_NODE_MAJOR or later is required (found $(node -v 2>/dev/null || echo none)). Install it, e.g. with nvm." >&2
  exit 1
fi
