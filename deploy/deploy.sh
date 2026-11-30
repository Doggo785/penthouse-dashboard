#!/usr/bin/env bash
# Copy the code to the server (tar over ssh: rsync is not installed there).
# The collector notices its code changed and restarts itself, so no sudo is needed.
set -euo pipefail
HOST=${PENTHOUSE_HOST:?set PENTHOUSE_HOST=user@server}
DEST=${PENTHOUSE_DEST:-penthouse-dashboard}
cd "$(dirname "$0")/.."
tar --exclude=web/data --exclude=__pycache__ -czf - collector web deploy config.example.json README.md |
  ssh -o BatchMode=yes "$HOST" "mkdir -p '$DEST' && cd '$DEST' && rm -rf collector deploy web/fonts web/*.html web/*.css web/*.js && tar -xzf -"
echo "deployed to $HOST:$DEST"
