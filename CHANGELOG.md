# Changelog

All notable changes to pr-chain. Versions follow [Semantic Versioning](https://semver.org): a breaking
change to `pr-chain.toml`, the `pr-chain` command or the work-folder layout bumps the major version
(the minor version while it is 0.x).

## [Unreleased]

### Added
- `[land] mode = "batch"`: approved PRs end `BATCH-READY` with their branch left alone, and `resume` lands them together through one batch PR built on current main (#26).
- A human approval stands across a push that changes no UI file: after the rerun passes review, audit and UI review,
  the gate moves to the new head, keeps the label and posts a note naming both heads, instead of asking again.
- `[tools] gh` names the gh binary; unset, the first gh on PATH is used, then the old fixed paths. One resolver
  (`config.gh_bin()`) serves the board, `pr-chain`, the agent-kit and the janitor.
- `[agent] env_allowlist` (opt-in) limits a stage agent's environment to the listed names plus `[agent] env`, and drops any
  value that starts like a GitHub token. `[agent] home = "per-stage"` gives each stage agent a fresh HOME that the kit removes.
- `plugin_api.pr_diff`, `runs`, `run` and `save_config` for hosts, so they no longer reach into `plugin_api._readers()`.
- The kit can be driven as a library by a host (the kollab plugin). `chain/config.py` reads nothing on import; a host calls
  `configure(settings, data_dir)` and every folder (work, worktrees, claims, prompts, fold worktree) sits under `data_dir`,
  so two installs on one host never collide. Prompts are seeded into `data_dir/prompts` once and never overwritten.
  `chain/plugin_api.py` has plain read functions (state, PRs, issues, spend, config, badge); `chain/atomic.py` writes state
  JSON whole or not at all. Stage agents no longer inherit `GH_*`, `GITHUB_*`, `KIT_*`, `PR_CHAIN_*` or `KOLLAB_*` variables.
  Standalone use is unchanged: the `bin/` scripts call `configure_standalone()`.
- `[[merge_checks]]` in `pr-chain.toml`: the lint and test commands the fold runs on a PR merged with main, so a
  non-Python repo (Rust, TypeScript) can use the chain. None configured keeps the Python default (ruff + pytest).
- Linux reviewers run under bubblewrap (`bwrap`): the checkout, the worktree root and tracked symlink targets are
  mounted read-only, the same paths macOS `sandbox-exec` denies. `require_sandbox = false` is no longer needed on Linux.
- Several repos on one host: each loop tags the chains it starts with `--repo <slug>` and counts only its own
  repo's chains against its threads; the picker ignores other repos' chains. Untagged chains (started by hand) still
  count for every repo. A `--repo` that does not match the config is refused.
- `exclude.txt` takes `branch:<prefix> <reason>` lines: every PR whose head branch starts with the prefix is skipped.
- The PR picker parks a PR stacked on a branch other than the default branch instead of picking it every lap.

### Removed
- Issue builds no longer require 5 GB of available space; the <code>PR_CHAIN_<!-- -->DISK_<!-- -->FLOOR_GB</code> setting is gone (#42).

### Fixed
- Fold checks inherit the chain's filtered child environment (#2).
- Required check names that contain a comma, such as `tests (ubuntu-latest, 3.11)`, stay whole through the config and
  agent-kit, so the chain sees those checks finish instead of waiting on CI forever (#19).
- Issue builds no longer require changelog fragments when `[changelog] fragment_dir` is empty (#32).
- A new human gate removes an older `human-approved` label and says so in its comment. The gate only counts a label
  added after it, so an old one never approved the new head but made the PR look approved.
- `pr-chain-loop` with no repo set (or only the template `owner/name`) exits 0 with a message naming the repo setting; it used
  to treat the template as a real repo and keep calling `gh`.
- `[ui] enabled = false` turns UI review off; it was read and then ignored, so every .tsx change still went to UI review.
- UI review with no `[ui] stack_script` ends STACK-DOWN with a clear reason, so the PR is held, never merged unreviewed.
- The managed install's `bin/pr-chain` wrapper now works when called through a symlink (#285). Installs made before this fix keep the old wrapper (upgrades swap only `current`): call `<root>/bin/pr-chain` directly, or point the symlink at a two-line `exec <root>/bin/pr-chain "$@"` script.

### Changed
- The loop runs up to 8 chains at once (`{"threads": 1..8}` in board-config.json, the board's /config page and setup);
  the cap was 4.
- The fold worktree defaults to `<worktree_root>/../pr-chain-train`, inside the same root as the stage worktrees
  (was agent-kit's `~/wt/<agent>-train`).
- `worktree-janitor` skips only the chain's own `pr-*` and `issue-*` folders in the worktree root; anything else
  there is judged like every other worktree (it was never cleaned before).

## [0.1.0] - 2026-11-20

### Added
- `pr-chain` command (`init`, `board`, `loop`, `janitor`, `path`; anything else goes to the chain), runnable with `uvx`.
- One config file: `~/.config/pr-chain/pr-chain.toml`, or `pr-chain.local.toml` in a clone.
- Review, review-fix, audit, UI review, CI wait and merge stages, each run by a fresh agent.
- Read-only reviewer sandbox on macOS (`[agent] require_sandbox`).
- `[limits]` overrides for `flow.json`; board prompt edits saved beside the config.
- Read-only web board, starter pack of CI workflows for the target repo.
- Runs on Linux and macOS: process working folders come from `/proc` on Linux and `lsof` on macOS; a missing tool is a failed call, not a crash.
