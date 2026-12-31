#!/usr/bin/env bash
# Run a load client while stages.bt watches its server. TRACED_CLIENT is the client and TRACE_FILE gets the maps.
set -euo pipefail
port=$1
if [ "$port" = -port ]; then port=$2; fi
# bpftrace ends with blank lines on standard output, which belongs to the client here.
swapped=$(( (port >> 8) | ((port & 255) << 8) ))
sudo -n bpftrace -f json -o "$TRACE_FILE" "$(dirname "$0")/stages.bt" "$port" "$swapped" </dev/null >/dev/null 2>"$TRACE_FILE.log" &
for _ in $(seq 100); do
  if grep -q tracing "$TRACE_FILE" 2>/dev/null; then break; fi
  sleep 0.1
done
grep -q tracing "$TRACE_FILE" || { cat "$TRACE_FILE.log" >&2; exit 1; }
sleep 0.2
code=0
"$TRACED_CLIENT" "$@" || code=$?
sudo -n pkill -INT -x bpftrace
wait
exit "$code"
