#!/bin/bash

set -euo pipefail

default_flags=(
    --disable-renderer-backgrounding
    --disable-backgrounding-occluded-windows
    --disable-accelerated-video-decode
    --disable-features=CalculateNativeWinOcclusion
)

qq_flags_raw="${QQ_EXTRA_FLAGS:-}"
if [ -z "$qq_flags_raw" ]; then
    qq_flags_raw="${default_flags[*]}"
fi
read -r -a qq_flags <<<"$qq_flags_raw"

source /scripts/desktop-accessibility.sh
if desktop_accessibility_enabled; then
    desktop_session_bus
    case " ${qq_flags[*]} " in
        *" --disable-renderer-accessibility "*|*" --disable-renderer-accessibility="*) ;;
        *)
            # Electron's native ATK bridge and Chromium's renderer tree are
            # separate switches. Keep any explicit renderer mode supplied by
            # the user, including --force-renderer-accessibility=complete.
            unset NO_AT_BRIDGE
            export ACCESSIBILITY_ENABLED="${ACCESSIBILITY_ENABLED:-1}"
            case " ${qq_flags[*]} " in
                *" --force-renderer-accessibility "*|*" --force-renderer-accessibility="*) ;;
                *) qq_flags+=(--force-renderer-accessibility) ;;
            esac
            # A custom QQ_EXTRA_FLAGS replaces the image defaults. Preserve
            # the background renderer for the covered client's virtual list
            # unless the deployment supplied its own switches or disabled
            # background collection. Do not disable global timer throttling.
            backfill="${SELKIES_AGGREGATE_BACKFILL:-true}"
            case "${backfill,,}" in
                false|0|no|off) ;;
                *)
                    for feature in renderer-backgrounding backgrounding-occluded-windows; do
                        case " ${qq_flags[*]} " in
                            *" --enable-$feature "*|*" --enable-$feature="*) ;;
                            *" --disable-$feature "*|*" --disable-$feature="*) ;;
                            *) qq_flags+=("--disable-$feature") ;;
                        esac
                    done
                    ;;
            esac
            ;;
    esac
fi

nice_level="${QQ_NICE_LEVEL:-0}"

if [[ "$nice_level" =~ ^-?[0-9]+$ ]]; then
    if [ "$nice_level" -ne 0 ]; then
        # nice already runs the command at the existing priority if the
        # requested adjustment is denied. A client crash is not a nice failure.
        exec /scripts/run-desktop-app.sh qq nice -n "$nice_level" /usr/bin/qq --no-sandbox "${qq_flags[@]}"
    fi
fi

exec /scripts/run-desktop-app.sh qq /usr/bin/qq --no-sandbox "${qq_flags[@]}"
