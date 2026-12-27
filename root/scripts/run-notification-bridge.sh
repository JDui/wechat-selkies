#!/bin/bash
set -euo pipefail

source /scripts/desktop-accessibility.sh
if desktop_accessibility_enabled; then
    desktop_session_bus
    # Stock Selkies enables system site packages. Older isolated virtualenvs
    # still need access to the distribution's matching PyGObject bindings.
    if ! python3 -c 'import gi' >/dev/null 2>&1; then
        export PYTHONPATH="${PYTHONPATH:+$PYTHONPATH:}/usr/lib/python3/dist-packages"
    fi
fi

NOTIFICATION_BRIDGE_LOG_PATH="${NOTIFICATION_BRIDGE_LOG_PATH:-/config/logs/notification-bridge.log}"
NOTIFICATION_BRIDGE_RAW_LOG_PATH="${NOTIFICATION_BRIDGE_RAW_LOG_PATH:-/config/logs/notification-bridge-raw.log}"
NOTIFICATION_BRIDGE_LOG_MAX_BYTES="${NOTIFICATION_BRIDGE_LOG_MAX_BYTES:-1048576}"
export NOTIFICATION_BRIDGE_RAW_LOG_MAX_BYTES="${NOTIFICATION_BRIDGE_RAW_LOG_MAX_BYTES:-10485760}"

# Current WeChat releases emit native notifications. Retire the legacy PulseAudio
# notification detector so application audio can never be mistaken for a message.
export NOTIFICATION_BRIDGE_AUDIO_WECHAT_ENABLED="false"

mkdir -p "$(dirname "$NOTIFICATION_BRIDGE_LOG_PATH")"
mkdir -p "$(dirname "$NOTIFICATION_BRIDGE_RAW_LOG_PATH")"
touch "$NOTIFICATION_BRIDGE_LOG_PATH" "$NOTIFICATION_BRIDGE_RAW_LOG_PATH" 2>/dev/null || true
chmod ug+rw "$NOTIFICATION_BRIDGE_LOG_PATH" "$NOTIFICATION_BRIDGE_RAW_LOG_PATH" 2>/dev/null || true

exec bash -c 'set -o pipefail; python3 -u /scripts/notification_bridge.py 2>&1 | python3 -u /scripts/size_limited_log_writer.py "$1" "$2"' \
    _ "$NOTIFICATION_BRIDGE_LOG_PATH" "$NOTIFICATION_BRIDGE_LOG_MAX_BYTES"
