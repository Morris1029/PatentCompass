#!/bin/sh
set -eu

group=${1:?cgroup directory required}
interval=${2:-1}
samples=${3:-0}

printf '%s\n' 'timestamp,memory_current_bytes,memory_peak_bytes,memory_swap_bytes,anon_bytes,file_bytes,inactive_file_bytes,kernel_bytes,memory_low,memory_high,memory_max,oom,oom_kill,oom_group_kill,cpu_usage_usec,cpu_user_usec,cpu_system_usec,cpu_periods,cpu_throttled_periods,cpu_throttled_usec'
count=0
while [ "$samples" -eq 0 ] || [ "$count" -lt "$samples" ]; do
    awk -v timestamp="$(date -u +%Y-%m-%dT%H:%M:%SZ)" '
        FILENAME ~ /memory.current$/ { current=$1 }
        FILENAME ~ /memory.peak$/ { peak=$1 }
        FILENAME ~ /memory.swap.current$/ { swap=$1 }
        FILENAME ~ /memory.stat$/ { memory[$1]=$2 }
        FILENAME ~ /memory.events$/ { events[$1]=$2 }
        FILENAME ~ /cpu.stat$/ { cpu[$1]=$2 }
        END {
            printf "%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s\n",
                timestamp,current,peak,swap,memory["anon"],memory["file"],memory["inactive_file"],memory["kernel"],
                events["low"],events["high"],events["max"],events["oom"],events["oom_kill"],events["oom_group_kill"],
                cpu["usage_usec"],cpu["user_usec"],cpu["system_usec"],cpu["nr_periods"],cpu["nr_throttled"],cpu["throttled_usec"]
        }
    ' "$group/memory.current" "$group/memory.peak" "$group/memory.swap.current" \
        "$group/memory.stat" "$group/memory.events" "$group/cpu.stat"
    count=$((count + 1))
    if [ "$samples" -eq 0 ] || [ "$count" -lt "$samples" ]; then
        sleep "$interval"
    fi
done
