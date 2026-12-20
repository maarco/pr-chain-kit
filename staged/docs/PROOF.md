# Proof the port works

All commands run from the repo root on 2026-11-18, with
a then-existing example config and `KIT_WORK` pointed at a scratch folder
(the real chain work folder is never touched).

## 1. Tests — `python3 -B` on every copied test file

```
test_board_agent.py: rc=0 | PASS
test_changelog_guard.py: rc=0 | test_changelog_guard: wiring pinned (fix() routes the guard through own_delta)
test_commands.py: rc=0 | PASS
test_drift.py: rc=0 | all drift checks passed
test_flow.py: rc=0 | all flow checks passed
test_janitor.py: rc=0 | all passed
test_loop.py: rc=0 | all loop checks passed
test_priority.py: rc=0 | all passed
test_redfirst.py: rc=0 | all redfirst checks passed
test_scenarios.py: rc=0 | all scenario checks passed
test_term_shots.py: rc=0 | all term_shots checks passed
test_ui_loop.py: rc=0 | all UI loop checks passed
test_ui_stack.py: rc=0 | all ui_stack checks passed
```

13/13 files, every exit code 0, run against the example config — the kit reproduces the
original setup's behavior.

Two janitor fixes were needed during the port and are covered by its test: busy-process and
skip-prefix comparisons now resolve macOS `/var` → `/private/var` symlinks before comparing.

## 2. Commands with the example config (GitHub calls read-only)

```
$ python3 -B bin/pr-chain --help        # rc=0
usage: pr-chain [-h]
                {models,pick,run,auto,land,issue,scout,resume,status,doctor,stop,clean} ...

$ python3 -B bin/pr-chain models        # rc=0
review  cmd:codex-luna-max       (<repo>/chain/models.json)
        runs: zsh -lic "codex exec ... -m gpt-6-luna ... 'Read <brief.md> and follow it exactly.' </dev/null"
...

$ python3 -B bin/pr-chain pick          # rc=0, read-only gh pr list against the configured repo
... PR list and next target ...
```

`pick` has no write path: it reads `gh pr list`/`pr view` and local state only. `--dry-run` exists on
`run`/`auto`/`land` and launches nothing.

## 3. Privacy and live checks

A historical privacy scan found only scrubber patterns and synthetic test data. The example
config for a public Python monorepo was also used for a read-only PR selection and a dry run with a scratch work folder.
A second public repository was checked with read-only selection; its dry run was not run.
The test fixture now uses neutral project and account values. These historical observations do
not establish current runtime behavior.

## 4. Installed package (uvx)

Built with `uv build`, run with `uvx --from dist/pr_chain-0.1.0-py3-none-any.whl pr-chain ...` and a scratch
`XDG_CONFIG_HOME` / `XDG_STATE_HOME`:

```
pr-chain init                      # wrote ~/.config/pr-chain/pr-chain.toml + models/commands/profiles.json
pr-chain pick                      # rc=0, read the configured repo
pr-chain run <pr> --dry-run        # RESULT: NOT-OURS for a PR by an account not in [accounts] authors
pr-chain board 8796                # /, /prs, /wiki, /config and /three/three.module.js all 200
[limits] prs_at_once = 5           # board /api/config reports prs_at_once 5
POST /api/config save_prompt fix.md
  -> ~/.config/pr-chain/prompts/fix.md holds the edit, old text in prompts/.history/
  -> the packaged chain/prompts/fix.md is unchanged
```

`chain/tests/test_user_overrides.py` covers the same rules without a build.
