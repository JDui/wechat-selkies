#!/bin/bash
# Source this file from the desktop watchdog and container health probes.
# Electron resolves the /usr/bin/qq symlink and spawns helpers with --type.
qq_main_pids() {
    pgrep -af '^(/usr/bin|/opt/QQ)/[q]q([[:space:]]|$)' |
        awk '!/[[:space:]]--type(=|[[:space:]])/ {print $1; found=1} END {exit !found}'
}
