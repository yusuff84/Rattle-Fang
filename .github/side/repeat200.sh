#!/bin/bash
# Repeat one test of the unpacked test programs. Arguments: the test, the CPUs, how many copies run at the same time, the seconds, and "suite" if all tests
# run again and again beside it. The current folder has the test programs.
set -u
test=$1 cpus=$2 copies=$3 seconds=$4 load=$5 here=$(dirname "$(realpath "$0")")
read -r number name expected < <(grep -F " $test" list); echo "test $number $name $expected"
program=./harness; status=0; ./harness "$number" || status=$?
if [ "$status" = 52 ]; then program=./io_harness; status=0; ./io_harness "$number" || status=$?; fi
echo "$program ends with status $status"
rm -f suite.*
if [ "$load" = suite ]; then
  (while [ ! -e suite.stop ]; do
     taskset -c "$cpus" bash run_tests.sh ./harness ./io_harness list 20 > suite.log 2>&1 || cp suite.log "suite.failed.$SECONDS"
     echo "$SECONDS" >> suite.rounds
   done) &
fi
python3 -I "$here/stall200.py" "$cpus" "$copies" "$seconds" "$program" "$number"
touch suite.stop; wait
if [ "$load" = suite ]; then
  echo "rounds of the suite: $(wc -l < suite.rounds)"
  for log in suite.failed.*; do [ -e "$log" ] || continue; echo "== $log"; grep -E 'FAILED|panicked|failed$|Err|no end' "$log" | head; done
fi
exit 0
