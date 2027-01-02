# pr-chain-kit

pr-chain takes the open pull requests on a GitHub repo and walks each one through review, fix,
re-review, audit, UI review, CI and merge. A fresh AI agent (Claude Code or Codex CLI) runs every
stage, so nothing reviews or fixes its own work. Agents have no GitHub access: the script alone
pushes, posts comments and merges.

![The board: the loop, open pull requests, issues, what runs next and the last results](https://raw.githubusercontent.com/maarco/pr-chain-kit/main/docs/images/board.png)

## How a PR moves

1. **Update branch.** Merge the base branch in if the PR is behind. A red required check sends the failing log lines to a fixer.
2. **Review.** A read-only agent checks out the exact head, runs probes and writes `PASS` or `FAIL` with findings.
3. **Fix.** On `FAIL`, a fixer addresses the findings (red test first). A *new* reviewer judges the fix. Capped at 4 rounds.
4. **Audit.** On `PASS`, a stronger model audits the head once more.
5. **UI review** (UI PRs only). A scratch copy of the app starts, a vision model reviews screenshots, and the shots are posted on the PR for a person.
6. **CI and merge.** The script waits for the required checks, approves with a second account and lands it individually or through a merge-flow batch, according to your configuration.

Every stop has a named end state (`MERGED`, `AWAIT-HUMAN`, `RESTING`, `CI-RED`, ...) and a one-line reason.

![One pull request: chain state, linked issue, review conversation and every step it took](https://raw.githubusercontent.com/maarco/pr-chain-kit/main/docs/images/pull-requests.png)

## Issues

`pr-chain auto` takes a free PR first, then builds a ready issue into a draft PR, and scouts if no issue is ready. A
`priority/p0` or `priority/p1` issue goes before a PR of lower priority.
Use `pr-chain issue <n>` to build one issue directly or `pr-chain scout` to scout directly. See
[the operator guide](docs/OPERATOR.md#commands).

## Setup

### Guided setup

Open your repository in Claude Code (2.1.275 or later) and type:

```text
/plugin install pr-chain --marketplace maarco/pr-chain-kit
/pr-chain:setup
```

The agent checks the requirements, installs the command, detects your repository, asks only what it cannot detect,
writes the configuration, puts any missing repository files in a pull request, and stops after a dry run. Nothing is
merged until you say so.

With Codex or another agent, give it this instruction:

```text
Read https://raw.githubusercontent.com/maarco/pr-chain-kit/main/plugin/skills/setup/SKILL.md and follow it to set up pr-chain on this repository.
```

The manual steps follow.

### 1. Prepare the target repository and accounts

Choose the GitHub repository whose PRs the chain will manage and a local clone of it. You need Python 3.14+, Git,
[`uv`](https://docs.astral.sh/uv/), the GitHub CLI (`gh`), and the Claude Code or Codex CLI. Authenticate the agent
CLI and check that the models you choose are available to your account. The kit can manage one target repo per config.

Log both GitHub accounts into `gh` and check `gh auth status`. PR authors cannot approve their own PRs: each PR needs
an eligible non-author approver, and the configured merger needs write access. The chain obtains credentials for named
accounts through `gh auth token --user`; confirm both accounts are accessible in the environment running the chain.
The default `gh` account opens batch PRs and must differ from the batch approver. Confirm its Git credentials can push
batch branches too. See [GitHub access in the operator guide](docs/OPERATOR.md#github-access-for-a-shared-organization-instance)
for shared-organization credentials and the scope of the permissions check.

Inventory the target's default branch, required check names, review rules, permitted merge methods, and any existing
merge automation. The chain uses merge commits and calls `gh pr merge` at a pinned head; an existing bot may merge
first. If you require GitHub's merge queue, configure its rules and CI separately and verify the end-to-end landing
behavior for your repository. The starter pack's `auto-merge.yml` is a gate and merge workflow, not GitHub's merge
queue. The kit's **merge-flow batch landing** is another feature again: it creates a PR containing multiple approved
heads; it does not configure GitHub's queue.

The [starter pack](starter-pack/README.md) provides example CI, review gates, changelog rules, and a protection
script. Adapt and review them before use: the script has account placeholders and required governance files, creates
a ruleset rather than configuring a merge queue, and its check names must be reconciled with your actual workflows
and `[accounts] checks`. Its `--check` mode is read-only; applying protection changes GitHub settings and requires
administrative access. You do not need to replace an existing working setup blindly.

### 2. Install and initialize

Install the command from Git, then preview initialization:

```bash
uv tool install git+https://github.com/maarco/pr-chain-kit
pr-chain init --dry-run
pr-chain init
```

Alternatively, run each command with `uvx --from git+https://github.com/maarco/pr-chain-kit pr-chain` in place of
`pr-chain`. `init` asks for the target's `owner/name`, local checkout, author and merger accounts, and required CI
checks. It writes one configuration folder, `~/.config/pr-chain/config/`, whose `config.json` links the settings,
workflow, models, prompts, GitHub, approval, environments and security files beside it. An existing folder is never
replaced: edit its files, or run `pr-chain init DIR` for a second one and select it with `PR_CHAIN_CONFIG=DIR/config.json`.
A `pr-chain.toml` from an older release is converted once, on the first start of this release, into a `config/`
folder beside it; after that the `pr-chain.toml` is not read again (see docs/OPERATOR.md, "Upgrading from a pr-chain.toml").
`init` detects the repository, checkout, default branch, your account and the branch's required checks, and offers them
as defaults. A script or agent can skip the questions:

```bash
pr-chain init --detect                                   # print what was found as JSON; writes nothing
pr-chain init --yes --approver SECOND_ACCOUNT --ui off   # never asks; names anything still missing
```

`--repo`, `--checkout`, `--default-branch`, `--author`, `--checks` and `--landing pr|batch` override what is detected.
`--yes` does not guess required checks: with none set on the branch, pass `--checks`.

Enter checks as a comma-separated list such as `package,ci/tests`. If a name contains a comma, enter a JSON array
such as `["package", "tests (ubuntu-latest, 3.14)"]` (or a `json:`-prefixed array).

The checks in `init` only verify Python, tool availability, a `gh` login, and that the checkout directory exists.
They do not verify the clone's remote, both accounts' access, agent authentication, GitHub rules, or the complete
landing path. New configs set a 500,000 daily token cap and enable reviewer sandboxing.

### 3. Configure the project

Edit `settings.json` in your configuration folder. Its sections and keys are the ones described in
[the commented template](pr-chain.toml):

- Verify `[repo] slug`, `default_branch` and `checkout` point at the intended repository. Set its Python interpreter,
  `run_prefix`, source paths and `[[merge_checks]]` as appropriate for its actual local tests.
- Set `[accounts] authors`, `trusted`, `merger`, `approver_of`, and `checks` for your workflow. Only PRs from listed
  authors are picked. Check names must match GitHub exactly. Each author needs a non-author approver with access.
- Write a project field guide with the repo map, local test commands, and paths agents must not touch;
  set `[project] field_guide` to its path.
- The shipped `models.json` runs every stage (build, scout, review, fix, gate, addendum, ui, escalate, redesign) on
  Codex (`codex-luna-max`). To use Claude or another model, edit the stage entries in the copied `models.json` to `cmd:` names from the adjacent
  `commands.json`, or use the board. Check the command, model, shell and CLI login work in your environment. See
  [model settings](docs/OPERATOR.md#commands).
- Choose where agents run. The default, `[runner] type = "local"`, needs Linux with bubblewrap (`bwrap`), and pr-chain
  takes no work without it. On a Mac, set `type = "host"`, which uses your own commands and logins, or `"container"`.
- With `host`, reviewers run under macOS `sandbox-exec` or Linux `bwrap` with writes to the checkout denied. When
  neither is installed they refuse to start unless `[agent] require_sandbox = false`; then only the post-run
  clean-worktree check guards, and a reviewer that changed the worktree has its verdict thrown out. Optional named
  sandbox profiles need `bwrap`; the config template describes them.
- Set `[ui] enabled = false` if you do not want UI review. Otherwise configure a project-specific stack script,
  frontend and screenshot settings; the template's example stack serves the kit's board, not your application.
- Review `[changelog]`, `[labels]`, and `[limits]` for your repo. Agents run unattended with permission prompts off;
  use a machine and accounts appropriate for that access.

Choose your landing mode explicitly:

```toml
[land]
mode = "batch"  # use "pr" for the default, individual PR landing
```

Batch mode enables the bundled merge-flow planner; no separate merge-flow installation is needed. It creates a batch
branch and PR and requires CI and repository rules that can run and pass on that PR, a merge-commit path, and a
non-author approver. The chain still checks the individual PRs' required checks. See [Batch landing](#batch-landing)
for how it behaves and how to roll it back. Start with `mode = "pr"` if you do not want batching.

### 4. Verify and run

```bash
pr-chain permissions                 # inspect configured credential permissions; see operator guide for limits
pr-chain pick                        # read-only: which PR would run next
pr-chain run <pr> --dry-run          # preview through the review launch; no agent or remote writes
pr-chain board &                     # http://127.0.0.1:8790
```

The dry run does not exercise agent execution or the full CI and landing path. Verify those with a suitable test PR
and inspect its results before starting the unattended loop. `pr-chain run <pr> --land` runs the chain for real and can
push, comment, approve and merge. In batch mode it can instead leave an approved PR `BATCH-READY`; `pr-chain resume`
advances waiting PRs and batches and can write to GitHub. `pr-chain loop` picks work and keeps up to two `resume`
processes going beside it:

```bash
pr-chain run <pr> --land             # real run
pr-chain resume                      # advance waiting work, including batches
nohup pr-chain loop &                # run continuously
```

Stable release updates are off by default and require an explicit managed installation. See
[the operator guide](docs/OPERATOR.md#stable-release-updates) for setup and recovery.

| What | Where |
|---|---|
| Your config | `~/.config/pr-chain/config/config.json` (`PR_CHAIN_CONFIG` overrides it) |
| Model choice per stage | `models.json` in the configuration folder |
| Prompts you edit on the board | `prompts/<name>.md` in the configuration folder |
| Limits (PRs at once, rounds...) | `limits` in the configuration folder's `settings.json` |
| Stage execution location | Optional `[runner]` settings; see [runner guide](docs/RUNNERS.md) |
| Run history, per-PR state, agent logs | `~/.local/state/pr-chain/work` |
| Stage worktrees | `~/.local/state/pr-chain/wt`, removed when a chain ends |
| The kit's own files | `pr-chain path` prints it |

Working from a clone: invoke the wrapper with `python3 -m pr_chain_kit.cli ...` from the clone root for
`init`, `board`, `loop`, and other commands. Chain
operations also work with `python3 -B bin/pr-chain ...`. A clone's gitignored `pr-chain.local.toml` wins over the
user config; `PR_CHAIN_CONFIG` wins over both. From a clone, board prompt edits go straight into `chain/prompts/`.

## Settings worth knowing

| Setting | What it does |
|---|---|
| `[repo] run_prefix` | Prefix for the merge-time lint and test commands, e.g. `["uv", "run", "--project", "{wt}", "--"]`. Empty: the configured python. |
| `[repo] commit_checks` | Optional repository commands run after builder/fixer commits and before push; failures return to that role with output. Each command has a 300-second limit. |
| `[paths] models_file` | Which model runs each stage (`commands.json` and `profiles.json` sit beside it). The board edits the same file. `init` points it at `~/.config/pr-chain/`. |
| `[agent] require_sandbox` | For the `host` runner. Reviewers run under macOS `sandbox-exec` or Linux `bwrap` with writes to the checkout denied. Set this to `false` only when neither is installed: then a reviewer that changed the worktree has its verdict thrown out. |
| `[ui] enabled` | `false` skips UI review, screenshots and the app stack. |
| `[ui] frontend_dir` | Frontend folder whose lockfile determines stage dependencies. Matching lockfiles share a cached install; differing lockfiles get a stage-local `npm ci`. Old shared installs remain available to running stages. |
| `[ui] build_dirs` | Folders the UI reviewer may build in, by default `dist` in the frontend folder. The host UI stage also gets writable Vite caches in its private dependencies. |
| `[notify] command` | Pages you when the loop is down, called with one message argument. |
| `[limits]` | Overrides any limit in `chain/flow.json`, e.g. `prs_at_once = 3` (PRs worked on at once) or `max_rounds = 4`. An unknown name is an error. |
| `[runner]` | Where stage agents run. The default `local` needs Linux with `bwrap`; `host` also works on a Mac; `container` needs a local Docker image. |

Agents run unattended with permission prompts off (`--dangerously-skip-permissions` /
`--dangerously-bypass-approvals-and-sandbox` in `chain/commands.json`). Run the chain on a machine
and accounts you are fine handing to an agent.

![The loop page: every stage, its model and its prompt, editable in place](https://raw.githubusercontent.com/maarco/pr-chain-kit/main/docs/images/loop-wiki.png)

## Batch landing

Merge-flow is included in the kit and is enabled by `[land] mode = "batch"` as described above. It plans batches;
GitHub repository rules and CI still govern the resulting batch PR.

For repos that require "branch up to date" and dismiss approvals on push: landing PRs one by one makes the chain merge
main into every waiting PR each time main moves, which drops its approval and reruns its CI. With `[land] mode = "batch"`
an approved PR's branch is left alone:

1. A chain ends `BATCH-READY`: the status and the approval are posted at the audited head; nothing is merged.
2. `resume` plans the ready PRs on current main (`chain/merge_flow.py`, `git merge-tree` only) and opens one batch PR.
   GitHub marks each PR in it merged when the batch PR merges.
3. Green checks (`SKIPPED` and `NEUTRAL` pass): the batch commit is verified to be exactly the approved heads on main,
   then approved and merged, unless a PR in it has a required check that is not green: then the batch is closed and that
   PR runs its chain. A batch that fails that verification, whose checks do not finish (no job has run for
   `ci_wait_max_minutes`, or a required check job exceeds `batch_ci_max_minutes`), or that fails to land twice, is closed too.
4. Main moves or a PR gets a new push: the batch PR is closed and planned again. A pushed PR runs its chain again. A
   batch PR closed by someone else is planned again on the next lap. That close, like the three at the end of step 3,
   is a strike for each waiting PR's head; a second strike at the same head rests the PR instead of planning it again.
   The unfinished GitHub Actions runs of a closed batch are cancelled, except one that is working on a self-hosted runner.
5. Red checks: the PRs are split in half and each half gets its own batch; a single red PR goes to a fixer, and rests
   when the same head is red a second time.
6. A PR that clashes with main, or whose base is older than the limit, takes main through the chain. A PR that clashes
   only with another ready PR (or is stacked on another branch) waits; `batch.json` in the work folder lists it as held.
7. A green batch waits while an open same-repository `release/*` PR has been updated in the last 24 hours. The batch
   PR gets a comment with the reason, and `resume` checks again. A release PR merge or close resumes the batch; so
   does 24 hours without a release PR update. Fork release branches do not hold batches.

While a PR waits, `<work>/exclude.txt` keeps it out of batches (it stays `BATCH-READY`). A hold or blocking label, a
removed human-approval label, a draft or a withdrawn review ends it `NEEDS-PERSON`. Either one closes an open batch
that holds the PR. A batch PR turned into a draft is left alone until it is ready again.

Known limit: if main moves faster than one batch's CI takes, batches keep restarting and none lands.

| `[land]` key | Default | Meaning |
| --- | --- | --- |
| `mode` | `"pr"` | `"pr"` lands each PR on its own; `"batch"` lands them together |
| `max_base_age_hours` | `48` | a PR whose merge-base with main is older than this takes main once |
| `merge_bot_wait_seconds` | `0` | both modes: seconds a merge bot of the repository gets to merge an approved PR before pr-chain does (up to 900) |
| `merge_confirm_wait_seconds` | `30` | seconds to retry checking that a confirmed merge commit reached the base branch (0 to 300) |
| `batch_branch_prefix` | `"merge-flow/batch"` | the batch branch is `<prefix>-<UTC yyyymmdd-HHMMSS>` |

The account that opens the batch PR (your default `gh` login) must differ from its approver
(`[accounts] approver_of`, else `merger`).

Roll back with `mode = "pr"`: `resume` then lands every `BATCH-READY` PR on its own. Close an open batch PR by hand first.

## Layout

```
pr-chain.toml        the commented config template
pr_chain_kit/        the `pr-chain` command (init, migrate-config, board, loop, janitor, updates, permissions,
                     validate-config, path; the rest goes to bin/pr-chain)
bin/                 pr-chain, pr-chain-loop, pr-chain-board, pr-chain-check-config, worktree-janitor
chain/               flow.json, prompts/, models.json, commands.json, board pages, tests/, ENGINE.md
agent-kit/           helpers the chain imports: kit.py, land/ (fold, land_pr, changelog_merge)
starter-pack/        CI workflows, DoD gate, branch protection, changelog-fragment rule
vendor/three/        three.js r186 (MIT) for the board's loop drawing
docs/                OPERATOR.md (running it), RUNNERS.md (stage runners), design.md (why it is built
                     this way), PROOF.md, specs/
changes/             issue-specific added, changed, or fixed fragments folded into the generated changelog
examples/            kit_ui_stack.py, the template's example [ui] stack script
tests/               browser proof scripts (.mjs) for board behavior
proofs/              issue-specific screenshots and visual verification artifacts
.github/             the tests of every pull request, the nightly release and the release workflow
.claude-plugin/      marketplace.json
plugin/              plugin/.claude-plugin/plugin.json, plugin/skills/setup/SKILL.md
```

## Tests

```bash
for t in chain/tests/test_*.py; do python3 -B "$t"; done
python3 -m pytest -q $(python3 -B chain/check_test_discovery.py)   # the modules that only run under pytest
```

CI runs the same files in parallel, then the pytest-only modules (`python -B chain/check_test_discovery.py` lists them)
and `starter-pack/tests`. The suite uses scratch repositories; tests may run real tools, downloads and a browser, but
never need a GitHub login.

## Contributing

Issues and pull requests are welcome: see `CONTRIBUTING.md` for setup, the rules for a PR and how releases
work. Changes per version are in `CHANGELOG.md`.

## License

MIT, see `LICENSE`. `vendor/three/` is three.js, also MIT.
