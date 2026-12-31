#!/bin/bash
# measure.sh BASE_HARNESS BASE_LIST INDEX_HARNESS INDEX_LIST OUT: alternate fresh processes on one CPU.
set -euo pipefail
out=$5
mkdir -p "$out"
run() { # role harness list section turn
  local id
  id=$(awk -v name="route_bench_$4" '$2 ~ name"$" {print $1}' "$3")
  test -n "$id"
  local status=0
  FANG_ROUTE_BENCH=$4 taskset -c 2 "$2" "$id" > "$out/$4-$1-$5.txt" 2> "$out/$4-$1-$5.err" || status=$?
  test "$status" = 50 || { echo "$4 $1 $5 ended with $status"; cat "$out/$4-$1-$5.err"; exit 1; }
}
run index "$3" "$4" work 1
run base "$1" "$2" setup 1
run index "$3" "$4" setup 1
for turn in 1 2 3 4; do
  for section in lookup dispatch depth; do
    if (( turn % 2 )); then order="base index"; else order="index base"; fi
    for role in $order; do
      if [ "$role" = base ]; then run base "$1" "$2" "$section" "$turn"; else run index "$3" "$4" "$section" "$turn"; fi
    done
  done
done
