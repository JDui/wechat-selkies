#!/bin/bash
# Sourced by Openbox autostart and the three launchers. Use the desktop user's
# existing D-Bus session, never create a separate session for a single client.
desktop_accessibility_enabled() {
    # Match the bridge's case-insensitive environment handling (e.g. True).
    local enabled="${SELKIES_AGGREGATE_ACCESSIBILITY:-true}"
    case "${enabled,,}" in
        false|0|no|off) return 1 ;;
        *) return 0 ;;
    esac
}

desktop_session_bus() {
    local dir="${SELKIES_RUNTIME_STATE_DIR:-/run/selkies-runtime}" address
    local file="$dir/desktop-session-bus"
    # Openbox, its watchdog and normal child processes inherit the address.
    # Standalone restarts may not. Only share it within abc's private runtime
    # directory, never via the persistent /config volume or a shell eval.
    if [[ "$EUID" == 0 || ! -d "$dir" || ! -O "$dir" ]]; then
        return 0
    fi
    if [[ "${1:-}" == publish && "${DBUS_SESSION_BUS_ADDRESS:-}" == unix:* ]]; then
        (umask 077; printf '%s\n' "$DBUS_SESSION_BUS_ADDRESS" > "$file") || true
    elif [[ -z "${DBUS_SESSION_BUS_ADDRESS:-}" && -f "$file" && -O "$file" ]]; then
        if IFS= read -r address < "$file" && [[ "$address" == unix:* && "$address" != *';'* ]]; then
            export DBUS_SESSION_BUS_ADDRESS="$address"
        fi
    fi
}

start_desktop_accessibility() {
    desktop_accessibility_enabled || return 0
    desktop_session_bus publish
    # D-Bus activates the packaged launcher. GetAddress starts the accessibility
    # bus before Qt or Electron checks for it. Do not change global GSettings
    # or enable a desktop-wide screen reader. Leave normal startup usable if
    # a custom base image does not provide the service.
    if [[ -z "${DBUS_SESSION_BUS_ADDRESS:-}" ]] ||
       ! timeout 3s gdbus call --session --timeout 2 --dest org.a11y.Bus \
           --object-path /org/a11y/bus --method org.a11y.Bus.GetAddress >/dev/null 2>&1; then
        echo '[start] AT-SPI bus unavailable, conversation sync may be limited' >&2
    fi
}
