# Kit board UI review stack

Issue: #54
Status: Implemented
Owner: pr-chain maintainers

## Problem
The kit enables UI review but has no `[ui] stack_script`, so board changes end `STACK-DOWN` before screenshots can be made.

## Goal and non-goals
Start the Board from the reviewed worktree on a free loopback port, populated with safe fixture data and no live GitHub access. This does not replace project-specific UI stacks.

## What people see
The normal six Board pages show representative PRs, issues, spend history, configuration and flow documentation. One PR waits at `AWAIT-HUMAN` and has a gate screenshot.

## Contract
`pr-chain.toml` sets `[ui] stack_script = "examples/kit_ui_stack.py"`. The script accepts `up --wt W --dir D --python P` and `down --dir D`, prints the loopback URL on successful startup, after the board has read its fixture PR and issue lists, and removes its stack directory on shutdown. The work folder is isolated under `D/fixture-work`; a local `gh` executable serves fixture JSON.

## Scenarios
- If the board UI reviewer starts the stack, then it receives a URL on an available loopback port.
- If it opens `/`, `/prs`, `/issues`, `/spend`, `/config`, or `/wiki`, then the corresponding Board page loads from the reviewed worktree.
- If it reads the PR or issue APIs, then it sees seeded data including the human gate state and screenshots.
- If startup fails or the stack is stopped, then the process is stopped and its temporary fixture directory is removed.

## Failure modes
- No free port: the OS port picker selects an available port; startup reports failure if the server cannot bind.
- Board process exits during startup: startup returns the captured log tail as an error.
- Board never becomes ready: startup terminates it and reports that it did not start.
- Board cannot read its fixture PR or issue lists: startup terminates it and reports that; no URL is printed.
- Fixture `gh` is missing: the board reports empty GitHub data from its standard error handling; the script always installs the stub before launch.
- Stack directory is missing during shutdown: cleanup is a no-op.
- A board process was already stopped: shutdown ignores the missing process and removes the stack files.

## Decisions
Use the kit Board itself and its existing work-folder data model because this stack reviews the kit's pages. Keep the fixture local and disposable so the UI reviewer never needs a GitHub account or network access.

## Test plan
`chain/tests/test_issue_54_ui_stack.py` starts the stack, checks that the fixture lists are read before the URL is printed, all six pages, the seeded PR/issue APIs, and the gate screenshot. `chain/tests/test_ui_stack.py` remains the sibling project's existing stack check.

## Docs and changelog fragment
`docs/OPERATOR.md`; `changes/54.added.md`.

## Open questions
None.
