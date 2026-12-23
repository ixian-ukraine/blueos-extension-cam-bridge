#!/bin/sh
# Docker creates the bind-mounted settings folder on the Pi owned by root. Take it
# over for `nobody`, then run the bridge as `nobody`.
set -e
dir=$(dirname "${SETTINGS_FILE:-/usr/blueos/extensions/cam-bridge/settings.json}")
mkdir -p "$dir"
chown -R nobody "$dir"
chmod 700 "$dir"
exec su-exec nobody python3 -m cam_bridge "$@"
