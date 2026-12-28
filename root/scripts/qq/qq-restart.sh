#!/bin/bash

set -euo pipefail

source /scripts/qq/qq-processes.sh

# Signal only real QQ clients, never the launcher or another shell mentioning QQ.
mapfile -t pids < <(qq_main_pids)
if ((${#pids[@]})); then
    kill -TERM "${pids[@]}" 2>/dev/null || true
    for _ in 1 2 3 4 5; do
        qq_main_pids >/dev/null || break
        sleep 1
    done
    # Do not kill a replacement client started during the grace period.
    while read -r pid; do
        for original in "${pids[@]}"; do
            if [[ "$pid" == "$original" ]]; then
                kill -KILL "$pid" 2>/dev/null || true
            fi
        done
    done < <(qq_main_pids)
fi

nohup /scripts/qq/qq-launch.sh >/dev/null 2>&1 &
