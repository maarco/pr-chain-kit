# Guided first-run setup

Issue: #78<br>
Status: Implemented<br>
Owner: pr-chain maintainers

## Problem
The existing initializer writes config before it has explained missing setup requirements, and it provides no preview mode. A new team can finish setup without knowing how to resolve missing Python, Git, GitHub CLI login, agent CLI, or checkout requirements.

## Goal and non-goals
Make `pr-chain init` report actionable setup requirements, preview its actions without writing, and seed a bounded daily token cap while preserving agent sandboxing. PyPI publication and the complete first reviewed PR flow are outside this slice.

## What people see
`pr-chain init --dry-run` asks the same configuration questions, reports the files it would create and the requirements it checks, and exits without creating config files. Normal setup names each missing requirement with a fix. Invalid repository slugs and the example placeholder prompt for another owner/name before setup continues.

## Contract
The CLI owns setup in `pr_chain_kit/cli.py`. The generated `[limits]` section enables `daily_token_cap = 500000`; `[agent] require_sandbox` remains true. A dry run skips all filesystem writes.

## Scenarios
- If `git`, `gh`, an agent CLI, or the requested checkout is missing, then setup names the missing requirement and a concrete installation or clone command.
- If `gh` exists but has no login, then setup directs the user to `gh auth login`.
- If the user selects dry run, then setup shows its planned files and checks without writing them.
- If the user completes normal setup, then config includes the 500,000-token cap and sandboxing remains enabled.

## Failure modes
- Invalid or incomplete repo/account answers stop before writing config.
- An existing config still blocks normal setup unless `--force` is given.
- An existing config in dry-run mode is left untouched and the output notes that a real replacement needs `--force`.
- Missing GitHub CLI is reported without attempting an auth command.
- Failed GitHub CLI authentication is reported with `gh auth login`.

## Decisions
The initializer keeps its existing interactive questions. Dry run builds the same config in memory, then skips directory creation and file copies. The daily cap uses the existing 500,000-token documented limit.

## Test plan
`chain/tests/test_issue_78_init.py` exercises the public CLI in isolated homes with stubbed external tools. It covers missing requirements, no-write preview, and generated defaults.

## Docs and changelog fragment
Update `README.md` and `docs/OPERATOR.md`; add `changes/78.added.md`.

## Open questions
None.
