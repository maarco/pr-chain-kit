#!/bin/bash
# The shell of the CI `tests` job: runs one step in its own process group and stops its processes when cancelled. The
# runner signals only the step's top process, and on macOS its last "kill entire process tree" kills only that one too,
# so the test files started through xargs or pytest ran on beside the next job (#1253).
set -m
bash -e "$1" &
child=$!
stop_step() {
  local -a stopped=()
  stop_tree() {
    local parent="$1" pid children
    kill -STOP "$parent" 2>/dev/null || return 0
    stopped+=("$parent")
    children=$(ps -A -o pid=,ppid= | awk -v parent="$parent" '$2 == parent { print $1 }')
    for pid in $children; do stop_tree "$pid"; done
  }
  stop_tree "$child"
  for pid in "${stopped[@]}"; do kill -KILL "$pid" 2>/dev/null || true; done
  kill -KILL -- "-$child" 2>/dev/null || true
}
trap 'stop_step; echo "step cancelled: stopped every process it had started"; exit 130' INT TERM
wait "$child"
