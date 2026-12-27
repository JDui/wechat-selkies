#!/bin/bash

source /scripts/desktop-accessibility.sh
if desktop_accessibility_enabled; then
    desktop_session_bus
    unset NO_AT_BRIDGE
    export QT_LINUX_ACCESSIBILITY_ALWAYS_ON=1
fi

exec /scripts/run-desktop-app.sh wechat /usr/bin/wechat "$@"
