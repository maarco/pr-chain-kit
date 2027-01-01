#!/bin/bash
# The shell of the CI `tests` job: runs one step in its own process group and stops the whole group when the step is
# cancelled. The runner signals only the step's top process, and on macOS its last "kill entire process tree" kills only
# that one too, so the test files started through xargs or pytest ran on beside the next job (#1253).
set -m
bash -e "$1" &
child=$!
trap 'kill -KILL -- "-$child" 2>/dev/null; echo "step cancelled: stopped every process it had started"; exit 130' INT TERM
wait "$child"
