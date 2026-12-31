#!/bin/bash
# prepare.sh TREE base|index: add the diagnostic test module to a checkout.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
tree=$1
mkdir -p "$tree/src/routing"
cp "$here/bench.rt" "$tree/src/routing/bench.rt"
cp "$here/adapter_$2.rt" "$tree/src/routing/adapter.rt"
printf '\n#[cfg(test)]\nmod adapter;\n#[cfg(test)]\nmod bench;\n' >> "$tree/src/routing.rt"
if [ "$2" = index ]; then cat "$here/counted.rt" >> "$tree/src/routing/index.rt"; fi
cat >> "$tree/BUILD.bazel" <<'B'

rattle_test(
    name = "route_bench",
    crate = ":fang",
    o3 = True,
    fallback = False,
    tags = ["manual"],
)
B
