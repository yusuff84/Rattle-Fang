#!/bin/bash
# guarded.sh COMMAND...: run a build, log its memory, and stop it before the host runs out, so that the log survives.
set -uo pipefail
timeout --kill-after=30 "${GUARD_MINUTES:-60}m" "$@" &
build=$!
tick=0
while kill -0 "$build" 2>/dev/null; do
  free=$(awk '/^(MemAvailable|SwapFree):/ {sum += $2} END {print int(sum / 1024)}' /proc/meminfo)
  if (( tick++ % 6 == 0 )); then
    echo "MEMORY $(date -u +%T) free+swap=${free}MiB; largest: $(ps -eo rss=,etimes=,comm= --sort=-rss | head -3 | awk '{printf "%s %dMiB %ds; ", $3, $1 / 1024, $2}')"
  fi
  if (( free < 1500 )); then
    echo "GUARD: stopping the build with ${free} MiB left"
    ps -eo rss=,etimes=,args= --sort=-rss | head -4 | cut -c1-600
    kill "$build"; sleep 5; bazel shutdown
    wait "$build"; exit 90
  fi
  sleep 10
done
wait "$build"
