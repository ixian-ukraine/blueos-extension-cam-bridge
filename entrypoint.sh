#!/bin/sh
# Docker creates the bind-mounted settings folder on the Pi owned by root. Take it
# over for `nobody`, then run the bridge as `nobody`. Nothing here may stop the
# bridge: if the folder can't be prepared, saving settings fails on the page instead.
file=${SETTINGS_FILE-/usr/blueos/extensions/cam-bridge/settings.json}
dir=$(dirname "$file")
case "$file" in
  /?*/*)  # an absolute path inside a folder other than / (never chown / or the app)
    mkdir -p "$dir" 2>/dev/null || echo "cam-bridge: cannot create $dir" >&2
    chown -R nobody "$dir" 2>/dev/null || echo "cam-bridge: cannot give $dir to nobody; saving settings may fail" >&2
    chmod 700 "$dir" 2>/dev/null || echo "cam-bridge: cannot chmod $dir" >&2
    if ! grep -q " $dir " "${MOUNTINFO:-/proc/self/mountinfo}" 2>/dev/null; then
      echo "cam-bridge: $dir is not a mounted folder; settings will be lost when the container is recreated" >&2
      export CAM_BRIDGE_SETTINGS_EPHEMERAL=1
    fi
    ;;
esac
exec su-exec nobody python3 -m cam_bridge "$@"
