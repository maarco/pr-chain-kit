#!/bin/bash
# The shell of the CI `tests` job: runs one step in its own process group and stops its processes when cancelled. The
# runner signals only the step's top process, and on macOS its last "kill entire process tree" kills only that one too,
# so the test files started through xargs or pytest ran on beside the next job (#1253).
set -m
step_id="run-step-$$-$RANDOM"
PR_CHAIN_STEP_ID="$step_id" bash -e -o pipefail "$1" &
child=$!
stop_step() {
  local -a stopped=()
  local -a handled=()
  local pid marked found handled_pid rescan stopped_pid
  stop_tree() {
    local parent="$1" pid children missed=0
    kill -STOP "$parent" 2>/dev/null || return 1
    stopped+=("$parent")
    children=$(ps -A -o pid=,ppid= | awk -v parent="$parent" '$2 == parent { print $1 }')
    for pid in $children; do
      if ! stop_tree "$pid"; then missed=1; fi
    done
    return "$missed"
  }
  rescan=0
  if ! stop_tree "$child"; then rescan=1; fi
  while :; do
    marked=$(/usr/bin/awk 'FNR == NR { marker = $0; next } \
      $0 ~ ("(^|[[:space:]])" marker "([[:space:]]|$)") { print $1 }' \
      <(printf '%s\n' "PR_CHAIN_STEP_ID=$step_id") \
      <(ps eww -A -o pid=,command=))
    for pid in $marked; do
      found=0
      for handled_pid in "${handled[@]}"; do
        if [ "$handled_pid" = "$pid" ]; then found=1; break; fi
      done
      if [ "$found" = 1 ]; then continue; fi
      handled+=("$pid")
      if ! stop_tree "$pid"; then rescan=1; fi
    done
    for ((found = ${#stopped[@]} - 1; found >= 0; found--)); do
      kill -KILL "${stopped[$found]}" 2>/dev/null || true
    done
    stopped=()
    if [ "$rescan" = 0 ]; then break; fi
    rescan=0
  done
  kill -KILL -- "-$child" 2>/dev/null || true
}
trap 'stop_step; echo "step cancelled: stopped every process it had started"; exit 130' INT TERM
wait "$child"
