#!/bin/bash
# Run a command in a memory group of its own, so that it cannot starve the runner. Print the peak and what used the memory.
# Arguments: seconds, command.
set -u
limit=$1; shift
group=/sys/fs/cgroup/guard
sudo mkdir -p $group
echo 13G | sudo tee $group/memory.max > /dev/null
echo 14G | sudo tee $group/memory.swap.max > /dev/null
( while sleep 10; do
    printf '%s group %s MiB swap %s MiB' "$(date -u +%T)" "$(($(cat $group/memory.current) >> 20))" "$(($(cat $group/memory.swap.current) >> 20))"
    ps -eo rss=,etimes=,comm= --sort=-rss | head -3 | awk '{printf " | %d MiB %ds %s", $1 / 1024, $2, $3}'; echo
  done ) > "$RUNNER_TEMP/memory" 2>&1 &
sampler=$!
bash -c 'echo $$ | sudo tee "$0/cgroup.procs" > /dev/null; exec nice -n 10 timeout --signal=TERM --kill-after=60 "$@"' $group "$limit" "$@"
status=$?
kill $sampler
echo "status $status, peak $(($(cat $group/memory.peak) >> 20)) MiB, swap peak $(($(cat $group/memory.swap.peak 2>/dev/null || echo 0) >> 20)) MiB, $(grep oom_kill "$group/memory.events" | tr '\n' ' ')" | tee -a "$RUNNER_TEMP/memory"
exit $status
