#!/usr/bin/env bash
# One-time setup on DogPenthouse: sudo ./deploy/install.sh (from the deployed folder).
# Installs the collector as a systemd service running as the calling user (read-only),
# adds the `maint` command and retires the image-watch timer (server-watch covers it).
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run it with sudo" >&2; exit 1; }
DIR=$(cd "$(dirname "$0")/.." && pwd)
RUN_AS=${SUDO_USER:?run it with sudo from your own account}

sed "s#@DIR@#$DIR#g; s#@USER@#$RUN_AS#g" "$DIR/deploy/penthouse-dashboard.service" \
  > /etc/systemd/system/penthouse-dashboard.service
ln -sf "$DIR/deploy/maint" /usr/local/bin/maint
systemctl daemon-reload
systemctl enable --now penthouse-dashboard.service
if systemctl list-unit-files image-watch.timer >/dev/null 2>&1; then
  systemctl disable --now image-watch.timer || true     # the script file itself is kept
fi
sleep 3
systemctl --no-pager --lines=5 status penthouse-dashboard.service
