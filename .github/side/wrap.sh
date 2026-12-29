#!/bin/bash
# Run the real Bazel and note which processes of a build ran and which came from the disk cache. This prints nothing itself.
arguments=(); log=
for argument in "$@"; do
  arguments+=("$argument")
  if [ -z "$log" ] && { [ "$argument" = build ] || [ "$argument" = test ]; }; then
    log=$(mktemp "@TEMP@/spawns/XXXXXXXX"); arguments+=("--execution_log_json_file=$log")
  fi
done
"@REAL@" "${arguments[@]}"; code=$?
if [ -n "$log" ]; then
  python3 -I "@TEMP@/inventory.py" add "$log" "$code" "$PWD" "$@" >> "@TEMP@/inventory.jsonl" 2>> "@TEMP@/inventory.err"; rm -f "$log"
fi
exit "$code"
