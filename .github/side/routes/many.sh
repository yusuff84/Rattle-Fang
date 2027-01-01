#!/bin/bash
# many.sh DIR OUT: 40 fresh processes of each harness in DIR (base, outlined, inplace), in rotating order on one CPU.
set -euo pipefail
dir=$1 out=$2
mkdir -p "$out"
arms=(base outlined inplace)
for turn in $(seq 1 40); do
  for place in 0 1 2; do
    if (( turn % 2 )); then arm=${arms[(turn + place) % 3]}; else arm=${arms[(turn + 2 - place) % 3]}; fi
    id=$(awk '$2 ~ "route_bench_dispatch$" {print $1}' "$dir/$arm.list")
    status=0
    FANG_ROUTE_BENCH=dispatch taskset -c 2 "$dir/$arm.harness" "$id" > "$out/many-$arm-$turn.txt" 2> "$out/err.txt" || status=$?
    test "$status" = 50 || { cat "$out/err.txt"; exit 1; }
  done
done
