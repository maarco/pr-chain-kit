# pr-chain operator guide

A few PRs at a time (`limits.prs_at_once`, 3 by default). Every stage is a NEW agent, so nothing reviews or fixes its own work. The script (not
the agents) pushes, posts and merges. This guide is the generic version of the operator skill the chain
was run with in production. Commands are written `pr-chain ...` (installed with `uvx`/`uv tool install`); from
a clone use `python3 -B bin/pr-chain ...`. Every project-specific value lives in one `pr-chain.toml` (see
`chain/config.py`); kit paths below are relative to the kit (`pr-chain path` prints it).

## Where it lives

| Thing | Path |
|---|---|
| The command | `pr-chain` (`pr_chain_kit/cli.py`): `init`, `board`, `loop`, `janitor`, `path`; anything else goes to `bin/pr-chain` |
| The script | `bin/pr-chain` |
| Continuous runner | `bin/pr-chain-loop` |
| Read-only web board | `bin/pr-chain-board` → http://127.0.0.1:8790 |
| Prompts, model config, rates, tests, board pages | the kit's `chain/` (`prompts/`, `models.json`, `commands.json`, `rates.json`, `tests/`, `board/`) |
| Your changes (kept across upgrades) | beside your config: `models.json`, `commands.json`, `profiles.json` (`[paths] models_file`), `prompts/<name>.md` (edited prompts), `rates.json`, and `[limits]` inside `pr-chain.toml` |
| What every agent is told | `chain/prompts/field-guide.md` plus the per-project file `pr-chain.toml [project] field_guide` points to |
| Every limit, label, end state and agent budget | `chain/flow.json` (`limits`, `labels`, `end_states`, `agent_calls`, `intake`, `nodes`); `[limits]` in `pr-chain.toml` overrides any `limits` value |
| Flow engine, built and OFF | `chain/chain_engine.py`, `chain_steps.py`, design `chain/ENGINE.md` |
| Config | `PR_CHAIN_CONFIG`, else `pr-chain.local.toml` in a clone, else `~/.config/pr-chain/config/config.json` (written by `pr-chain init`). A path that names a `pr-chain.toml` from an older release is converted once to a `config/` folder beside it and never read again: see "Upgrading from a pr-chain.toml" below |
| All run state | the `[paths] work` folder, default `~/.local/state/pr-chain/work` (ledger.jsonl, prs/<n>/, logs/, focus.json); worktrees in `~/.local/state/pr-chain/wt` |
| Shared helpers | `agent-kit/` (`kit.py`, `land/fold.py`, `land/land_pr.py`, `land/changelog_merge.py`) |
| Worktree cleanup for non-chain lanes | `bin/worktree-janitor` |
| Design history and known weak spots | `docs/design.md` |

The `bin/pr-chain` and `bin/worktree-janitor` help options are available before `pr-chain init` creates a configuration.

When `[ui] frontend_dir` is set, stage worktrees with the checkout's lockfile share a cached `npm ci` install.
Stages with a different lockfile install their own dependencies. Shared installs are stored under the work folder
and retained when the checkout lockfile changes, so stages already using an older install can finish safely.

`[accounts]` must be a TOML table; a scalar setting such as `accounts = "broken"` is rejected at startup with a
configuration error. `[accounts] checks` must be a TOML string list; a scalar string is also rejected. Empty and
whitespace-only check names are rejected. Names containing commas stay intact. The chain passes the list to agent-kit as a
`json:`-prefixed JSON array in `KIT_CHECKS`; existing comma-separated `KIT_CHECKS` values remain supported.
The `pr-chain init` prompt accepts comma-separated names or a JSON array (with or without a `json:` prefix), and
`chain/merge_flow.py --checks` accepts comma-separated names or a `json:`-prefixed array. In the shell, quote the
entire argument so the JSON quotes reach the parser, for example `--checks 'json:["package", "tests (ubuntu-latest, 3.14)"]'`.
`chain/merge_flow.py --prs` accepts a comma-separated list of positive PR numbers and reports malformed lists as a usage error.
When opening a merge window, merge-flow ignores issue references from landed PR bodies that cannot be converted to issue numbers.

At landing, the helper reads the active required status checks for the PR's base branch from GitHub, including branch
protection and rulesets. If GitHub reports that rulesets require a plan upgrade or a public repository, the helper
uses classic branch protection when it is available. If the same exact plan-upgrade response makes both policy
sources unavailable, the helper requires the chain's configured checks on the PR head. Other ruleset or classic
protection API errors stop the land.
Optional red checks do not stop a land; a required check that is failing or still pending does.
Review and audit briefs call out red or running non-required checks. Red entries include the failed step and a sanitized log tail when an Actions log is available; reviewers explain whether each red check came from the PR, also fails on the base for another reason, or is unrelated. A red optional check does not stop the chain by itself.
Merge-flow requires the newest run for each required check name to pass; with no required names, at least one check
must be reported and the newest run for every reported check name must pass.
A batch PR with a null body, malformed merge-flow marker JSON, or an unterminated marker is rejected as an invalid window.

## GitHub access for a shared organization instance

Install one GitHub App in the organization and select only the repositories that the shared instance will serve. Give it
these repository permissions:

| Permission | Access | Used for |
|---|---|---|
| Contents | Read and write | Read branches and push reviewed changes |
| Pull requests | Read and write | Read, create, comment on, review and merge pull requests |
| Issues | Read and write | Read issues and file follow-up issues |
| Checks | Read | Read required CI results |
| Metadata | Read | Required by GitHub for repository access |

`Commit statuses: read` and `Workflows: write` are optional. Add them only when the instance must read legacy commit
statuses or push changes to workflow files. The doctor accepts these two known optional grants; remove either when the
corresponding workflow does not use it. It reports all other grants beyond the required set as excessive.

Put the App installation credential in the host's secret manager and expose it to the `pr-chain` process as `GH_TOKEN`
or `GITHUB_TOKEN`. For the permissions doctor, also expose `PR_CHAIN_GITHUB_APP_ID` and
`PR_CHAIN_GITHUB_APP_PRIVATE_KEY` from that secret manager. The doctor signs a short-lived App JWT in memory to read the
installation permission map; it does not save the JWT or key. Never put a token or private key in `pr-chain.toml`, a
repository, a command argument, or a log. Use short-lived installation tokens; renew them before their one-hour expiry.
Store the App private key only in the secret manager, rotate it by adding a replacement key in GitHub, updating the
secret, confirming the service can authenticate, then removing the old key. Limit the installation to selected
repositories and revisit its permissions when the workflow changes.

For setup, create a GitHub App owned by the organization, set the repository permissions above, install it on the
selected repositories, and configure the host's secret manager to mint and refresh installation tokens. The kit does not
create the App or manage the cloud secret manager. Run `pr-chain permissions` after configuring the service environment;
it checks the App installation permissions for the configured `[repo].slug` and returns a nonzero status when grants are
missing or excessive. For a classic token it checks the required `repo` and `workflow` scopes. Fine-grained token grants
are not exposed by GitHub's user response, so the doctor reports them as unverifiable; use the token's GitHub settings to
confirm repository selection, expiry, and permissions. The doctor never displays credential values.

For a fine-grained token, set the shortest practical expiration, create and verify a replacement before expiry, update the
host secret, then revoke the old token. Keep its repository selection limited to the repositories served by the instance.

The minimum supported setup still uses one `[repo].slug` per chain process. A shared host can run separate configured
processes for several repositories against the same App installation. Who may start or stop those processes, change
budgets, or approve merges, and a cross-repository audit log, are future work.

## Stage order

0. Carry before review. A new run first looks for an earlier audit or addendum PASS of this PR with no
   FAIL after it. Same head: review and audit are skipped. Head moved only by merging the base branch:
   one merge-only addendum (~3 minutes) covers the new head. No earlier PASS: the full review runs.
1. Fold the base branch in if the branch is behind (ordinary merge, no model). Then one look at CI: a red
   required check sends the failing log lines to the fixer and no reviewer runs on that head. Red checks outside
   `[ci] checks` do not trigger a fixer or a rerun. Before a red required check reaches a fixer, the chain
   folds in newer base commits and checks the resulting head again; the finding names the base commit included
   in that checked head. If all red required
   checks are confined to a platform the chain host does not run, a readable test failure and traceback go
   to a fixer with the log and an instruction to explain the platform difference. If the log has no readable
   test failure, or the same platform job is still red after the fixer pushes, it stops as `NEEDS-PERSON`.
   If a failed job ran on the host platform, including when a run-level URL
   makes its relationship to the required check ambiguous, the normal red-CI path applies. When every
   failing test also failed in the base's recent CI runs, the script reruns the failed jobs once instead
   of calling a fixer (`main_flake_rerun`). Missing or pending required checks keep the PR in `WAITING-CI`;
   after `ci_wait_max_minutes` the reason asks an operator to inspect CI and frees the focus slot for other work.
   Resume keeps checking without launching a fixer merely because time passed.
2. REVIEW (read-only, clean copy at the exact head). Its brief includes the configured required checks and the CI results and run IDs reported for that head. Writes `verdict.md`; line 1 is `PASS` or `FAIL`.
3. FAIL → FIX (new agent, red-first, commits locally; its brief includes the same head-pinned CI evidence, then the script checks and pushes). Back to 2. Cap: `--max-rounds` (default 4, `flow.json limits.max_rounds`). Only `-1` disables a limit; other negative values do not remove the cap.
   Per-run workflow counts reset when a fresh chain starts after `RESTING` or another retryable park, `RECOVERY-RETRY`, an older-head gate/CI state, or an unclaimed `BATCH-READY` save. A same-head `WAITING-CI` continuation and recovery from a saved `running` checkpoint keep their counts. The PR-wide agent-run cap continues across runs.
   When the controller encounters a base merge conflict, the coordinated fixer receives a pending merge against
   the pinned base in its private checkout. Existing fake test keys on that base do not block the merge, while new secret-like
   content from fixer changes remains blocked. The controller verifies that the fix includes that base before publishing the branch.
4. PASS → GATE audit (cap `max_audits`, 2). Audit FAIL goes to a fixer and the loop continues.
5. UI PRs only (when `[ui] enabled`): a scratch app stack (the `[ui] stack_script`), then a vision review
   by a fresh agent whose brief carries a block about this one PR. Line 1 of `ui-verdict.md` is `PASS`,
   `FAIL` or `STACK-BROKEN`; `NOT-SHOWN` is treated as no verdict and retried. FAIL → UI fixer and only the vision review reruns (cap `max_ui`, 3). PASS →
   blank, unreadable, or malformed screenshots (including PNGs with extra decompressed image data) are re-shot once; if any remain, UI review ends `UI-NO-VERDICT` and no human-gate comment is posted. Otherwise
   the screenshots are posted on the PR and it waits for a person (`AWAIT-HUMAN`). A retry at the same
   head keeps the existing gate comment if it still exists; a deleted comment is replaced. A GitHub rate-limit
   error during `resume` leaves the waiting state in place for the next pass. Comments, reviews and inline
   comments containing `<!-- agent-note -->` are ignored as agent notes. If a fixer disputes human feedback
   without a commit, the PR returns to `AWAIT-HUMAN`; the disputed comments are not sent again, while new
   feedback and approval can still proceed.
   The kit's `pr-chain.toml` uses `examples/kit_ui_stack.py`: it starts this checkout's Board against a
   disposable work folder with sample PRs, issues, ledger rows and gate screenshots, plus a local `gh` fixture.
   Other projects keep their own `[ui] stack_script`; it must start the PR worktree and return its loopback URL.
6. Required CI, then merge (approve as the non-author account from `[accounts] approver_of`, merge
   commit). A person's approval (the `[labels] human_approved` label after the gate comment) stands for
   the gate head and any base-only move of it on every later run. If that approver cannot write commit
   statuses, `land` posts `review/independent` as the merger account instead. The approver still approves
   the PR, and the merger account must have write access. If GitHub CLI refuses the final merge because
   the head is behind the base, the run treats that as main moving and folds the base in before retrying.
   After the turn of a merge bot (`[land] merge_bot_wait_seconds`), a temporary `UNKNOWN` merge state is
   retried every five seconds for up to two minutes. `BEHIND` and `DIRTY` return through the base-move path; `CLEAN` and `UNSTABLE`
   continue landing. If it remains `UNKNOWN` for two minutes, landing stops with the existing not-ready
   message. A changed head, closed PR or completed merge ends the wait immediately.
   If a merge reply is lost, reconciliation clears its pending request when GitHub reports the PR open at
   a different head; `--match-head-commit` means the old request cannot merge that head. Disconnects and
   server errors stay pending until GitHub confirms an outcome.
   A push that changes no UI file (`[ui] paths_regex`) keeps it too: the run still reviews, audits and shoots the new head, then the gate moves
   to that head without asking again and says so on the PR. Checks still running: the PR ends
   `WAITING-CI`, its slot is freed, and `resume` lands it once CI is green.
   When a required Actions check is red, the fixer receives failure lines and error annotations from failed jobs
   in its workflow run, including jobs behind an aggregate check. Job names identify the source of each line. If
   another job in that run is still open and `gh run view` cannot return the finished job's log, the chain reads
   that job's Actions log directly; if neither path works, the findings name the log-read error.
   If every failed required job carries GitHub's self-hosted runner lost communication annotation, the chain reruns
   the failed jobs once for that head and waits. A second lost-runner failure parks the PR with that reason; a readable
   test failure after the retry keeps the existing fixer route.

Configured merge-check failures include the exit code and the last output in stdout/stderr write order.
For a suite of standalone test files, the `python-suite` example in `pr-chain.toml` reports the failing
file and exit code even when the test exits without output. Adapt its test path to your project.
For a check named `python-suite`, fold runs only changed `test_*.py` scripts, one at a time; source-only
changes defer the full suite to required CI after the merge is pushed. A nonzero result or timeout is rerun
once by itself with a fresh check timeout. If that retry passes after the suite budget is used, remaining
changed test scripts defer to required CI. A passing retry is recorded as `fold-flake` in the ledger and filed
or appended to an existing issue for that file. A test that keeps failing also runs once on the merged main alone; a
timeout is compared with main before the rerun. When main fails it on this host too, the fold records `fold-main-red`
in the ledger, pushes the merge and leaves the test to required CI. A persistent timeout or failure names its test in the finding,
so a different test or failure type does not count as the same finding on the next round. Required CI remains
responsible for the full test suite.

Before a merge check starts, fold acquires a host-wide file-lock slot shared by all repositories. Set
`PR_CHAIN_CHECK_SLOTS` to the slot count (default `1`) consistently for every loop on the host. The lock directory
defaults to `/tmp/pr-chain-check-slots`; `PR_CHAIN_CHECK_SLOT_DIR` selects another shared writable directory. A waiting
check logs the occupied slots and its acquired slot. The check timeout starts after acquisition, and the operating
system releases the lock when its holder exits, so stale lock files need no cleanup.

If a merge-time check reports a filesystem quota or space exhaustion diagnostic, the chain parks the PR in
`NEEDS-PERSON` instead of sending the failure to a fixer. Check the affected host filesystem and quota, free enough
resources, then remove the `chain/needs-person` label to allow a retry. The reason includes the diagnostic.

## What each agent is told

A brief is the stage's file in `chain/prompts/` of the installed release (or your edited copy in `prompts/` beside your config, which wins) with `field-guide.md` (plus the per-project guide from
`pr-chain.toml`) inlined where the file says `{{GUIDE}}`. `addendum.md` and `scout.md` carry no guide.
The brief an agent actually got is `brief.md` in its round folder under `<work>/prs/<n>/`.
A new configuration gets a copy of every text. A copy that nobody edited is only a record: the installed release's text is used, so the
corrections of a release reach the agents. A copy counts as edited when it differs from what was copied and from every text released
before that was recorded, or when it was saved on the board. To keep an old text on purpose, save it on the board's `/wiki` page.

- Agents have no GitHub access on purpose: they run with a full shell and approvals off, so the script
  strips `GH_TOKEN`/`GITHUB_TOKEN` and points `GH_CONFIG_DIR` at an empty folder. The script posts their
  files (`verdict.md` as PR comments, `new-pr-body.md` as the PR body, `Follow-up:` bullets as issues).
  A fixer that ends BLOCKED over GitHub access means the brief is wrong, not the PR.
- Agents run the local check commands from the project field guide and paste each result line into their
  report. The script checks only: clean tree, no changelog edit (the `[changelog] forbidden` list), lint
  on added lines, and for builders a `[changelog] fragment_dir` fragment plus a test file — then pushes.
- Build and fix worktrees install a Ruff pre-commit hook for staged added Python lines. The field guide
  gives agents the exact command to run; the final gate also tries Ruff's safe fixes before rejecting findings.
  Both gates and the safe fixes use Ruff from the configured Python interpreter, regardless of the Ruff on PATH.
  Fix rounds check only their added lines that are also in the PR delta, excluding earlier PR lines and changes
  brought in by a main merge. Build rounds check the whole PR delta.
- Unrelated findings become issues, ranked: each distinct `Follow-up:` bullet is filed as its own issue
  with a `priority/p<N>` label; `pick_issue()` sorts by that label first, so the harmful ones build first.
- Config-derived placeholders `render()` fills from `pr-chain.toml`: `{{ENV}}` (the `[agent] env`
  prefix), `{{RULES_DOC}}`, `{{FE}}`, `{{FRAG_DIR}}`, `{{PW_CACHE}}`.

## End states and what each needs

Batch landing supports GitHub SSH remotes with explicit ports, such as
`ssh://git@github.com:22/owner/repo.git`.

| Status | Meaning | Next action |
|---|---|---|
| `running` | a chain process owns it now | wait; read the newest round folder |
| `STOPPED` | the chain stopped; `why` names the cause. A stop caused by the STOP file stays parked | remove `STOP` from the work folder and run `pr-chain run <n> --land` for a STOP-file stop; for another cause, follow `why` |
| `READY` | review and audit passed, no `--land` | `pr-chain land <n> --land` |
| `AWAIT-HUMAN` | UI screenshots or a dependency-update summary are on the PR | a person adds the human-approved label or comments; `pr-chain resume` then lands it or sends the comment to a fixer. If the PR head changes, the loop resumes review on the current head; `pick --all` shows the PR as eligible. On the board's Pull Requests page, View Screens / Approve Screens (UI) or Approve Update (major/protected dependency bump) adds the label for the audited head |
| `RESTING` | the models could not finish it at this head (round/audit cap, same findings twice, UI cap, a conflict) | nothing by hand; `why` in STATE.json names the reason. The automatic loop retries it after 1, 2, 4, then 8 hours, or as soon as the head changes. Each wake starts a fresh run while per-PR limits continue |
| `MODEL-LIMIT` | the account behind one model command is out of usage; the pause applies to that command across PRs | no person action or retry is needed; `pr-chain status` and the board show when the pause began and the next check. The loop asks the command for one word every 10 minutes and resumes the same stage when it works. If the pause state is unreadable, agent starts stay blocked until `<work>/model-limits.json` is repaired |
| `STUCK` | a reviewed head failed repeatedly with new findings in the same area; the chain filed a design issue and stopped. A redesign also stops here if closing the defect would cut a capability required by the linked issue. A new head gets a review before this limit applies | read `why` and the filed issue |
| `NEEDS-PERSON` | the PR-wide agent-run cap was reached; red CI only ran on an unsupported platform; foreign-platform CI has no readable test failure or remains red after a fix; a `linked_issue` / PR-metadata-only blocker requires manual GitHub edits; or a new push lifted STUCK more than `stuck_lifts_max` times and it came back each time; label `chain/needs-person` | a person reads `why`; removing the label restarts it on the next scheduled lap with fresh per-run counters, once GitHub's issue timeline shows the label removed after the park (a park whose label never landed, or whose timeline cannot be read, stays parked). A pass that cannot reserve PR capacity logs the PR number and leaves the existing park intact, so a later pass can pick it when capacity is free. A cap park also needs runs under the cap: Allow More Runs gives that. A park whose reason names a missing capability or configuration is reconsidered after that configuration or the chain version changes. The ledger count is retained, so after the cap use **Allow More Runs** on the PR's `/prs` page (6, 12 or 24 more runs for that PR only), or raise `[limits] max_agent_runs_per_pr` for every PR |
| `POLICY-HOLD` | the only fix breaks a project rule (history rewrite, force push), or the PR body declares a hold only its owner can lift | the owner decides; the saved head stays parked even if `chain/needs-person` is removed, and a new head makes it eligible for another pick |
| `BATCH-READY` | approved at the audited head; batch mode waits for batch landing | In batch mode, the loop's dedicated batch turn plans it into a batch PR; a moved head or main conflict queues a chain for a normal resume pass first. In PR mode, it rechecks the head and approval, then resumes the chain; a moved head starts a fresh chain, and withdrawn approval waits for a person |
| `WAITING-CI` | everything passed, required checks still running; the slot is free | nothing: `resume` lands it when CI is green |
| `CI-TIMEOUT` / `CI-RED` | required checks did not go green (a base flake was already rerun once) | nothing: the loop runs it again (3 per head); red required checks go to the fixer before any review |
| `STACK-DOWN` | the scratch UI stack did not start, the UI reviewer answered `STACK-BROKEN`, or no `[ui] stack_script` is configured | the loop retries (3 per head); with no `[ui] stack_script` it does not retry until one is configured. `BUILD-FAILED` is a state of an issue, not a PR: see [Failed and Blocked Issue Builds](#failed-and-blocked-issue-builds) |
| `RECOVERY-RETRY` | shared resume could not continue the saved PR workflow state, or an isolated fixer worker could not start | the loop retries at the same head up to 3 times; after that, read `why` and use **Reset Retries** on the `/prs` page. A GitHub rate limit still wakes when the limit ends |
| `LAND-STOPPED` | merge refused; `why` holds the reason (example: PR body has no `Fixes #N` link) | fix the named thing on the PR; `resume` lands it again once the PR changed, 3 times per head |
| `MAIN-MOVING` | still behind base after 3 folds | run it again later |
| `NO-VERDICT` / `UI-NO-VERDICT` / `ERROR` | the machinery failed, not the PR | nothing: `pick` hands it out again at the same head, 3 times per head; after that read that folder's `out.jsonl` tail. A GitHub rate limit, an HTTP 5xx or a timeout is marked `transient, not counted` and uses none of the 3, up to 10 times per head |
| `FETCH-FAILED` | the remote fetch of the PR head failed before its worktree was made: the head is not in the clone yet, or the remote did not answer | nothing: `pick` hands it out again at the same head, 3 times per head; the `fetch-failed` line in `ledger.jsonl` holds the git error |
| `NOT-OURS` | the PR author is not in `[accounts] authors` | never touched by design |
| `MERGED` | done | nothing |

When a `fix`, `ui_fix`, `land_fix` or `redesign` agent cannot start, the chain retries it (`machine_failure` to `RECOVERY-RETRY`). A `workflow.json` saved before that route existed still works: the chain adds the route when it loads the file and leaves the file as it is. Startup and `pr-chain-check-config` reject any other target.

When a cached PR list does not show `chain/needs-person`, the picker checks the current label before releasing a parked PR. If that read fails, the PR stays parked until a later check succeeds.
`pick --all` names the `chain/needs-person` label when it is still holding a parked PR.

Folder names under `prs/<n>/`: `r2-review` = round 2 review, `r1a1-gate` = round 1 audit 1, `r2-ui` =
round 2 vision review, `r1c-addendum` = the merge-only addendum that stood in for round 1's review and
audit. Suffixes `.old<digits>` / `.stale<digits>` are earlier tries kept for the record.

## Why is the chain stuck? The place log

A place is one of the `[limits] prs_at_once` slots. Open `<work>/places.log` and search for the number, for example
`grep "PR #31 " <work>/places.log`. The last line for a number is its current story:

```
2026-01-05 14:05:11 | PR #31 | could not start | all places are taken | places 12 of 12 | held by: PR #7 (being worked on), PR #9 (waiting for CI checks)
```

The parts are time, number, what happened, why, and places used of the limit. What happened is one of: took a place,
gave its place back, parked and keeps its place, parked and gave its place back, taken over from a dead run, could not
start, not tried by the retry pass, still holds its place, place outcome unconfirmed. The last wording means a shared-state
write may have completed without its response reaching this run; the count remains the last one this host confirmed.

- A line is written only when what happened or the reason changed for that number, so an old last line still applies.
- The count is what this host saw at its last reservation, adjusted by its own changes since. Another host's changes show
  at the next reservation.
- A line for `all waiting PRs` means that a retry pass was started with `--count 0`. It looked at none, so it names none.
- Issues are numbered `issue #N`. Batch landing and the scout take no place and write no line.

## Commands

`pr-chain init` and `pr-chain init --dry-run` exit nonzero when setup requirements are missing;
resolve the reported requirements before running init again. A relative checkout path is resolved from the
current working directory and saved as an absolute path.

```bash
pr-chain init                 # configure pr-chain and check setup requirements
pr-chain init --dry-run       # preview setup without writing files
pr-chain init --detect        # print the detected repo, accounts and checks as JSON; writes nothing
pr-chain init --yes --approver NAME --ui off  # never asks; fails naming what is missing (see init --help)
pr-chain init DIR             # write the configuration folder somewhere else; select it with PR_CHAIN_CONFIG=DIR/config.json
pr-chain migrate-config OLD.toml NEW_DIR   # one-time: turn a pr-chain.toml from an older release into a configuration folder
pr-chain pick                 # which PR is next and who owns the rest (--all shows skipped rows); requires an existing work folder
pr-chain run 970 --land       # the loop: review/fix/audit/UI/CI/merge
pr-chain land 970 --land      # skip review/fix: gate + land at the current head
pr-chain auto --land          # first free PR; none free: build an issue; none: scout (what the loop starts)
pr-chain issue 54             # build issue 54 into a DRAFT PR with one fresh builder
pr-chain accept 54            # add status/accepted to open issue 54 so the background loop builds it in its normal order
pr-chain scout                # one scout reads the code and files up to --scout-max well-evidenced issues; removes its worktree, also when the issue-list read fails
pr-chain resume               # PRs waiting on a person
pr-chain status               # PR statuses; flags mismatched parked claim wake states
pr-chain models               # effective model per stage and its source
pr-chain report [--json] [--since DAYS] [--no-git] [--main BRANCH]   # read-only effectiveness report from the ledger; DAYS must be zero or greater
pr-chain simulate-spend 123 124 --build-model sonnet --review-model sonnet --fix-model sonnet --gate-model opus \
  --effort medium --parallelism 2 --review-rounds 2
pr-chain report --export csv   # project spend, effort and outcome export
pr-chain report --export markdown
pr-chain doctor               # stale state, stray labels, loop down, temp usage, a saved workflow that differs; writes doctor.json
pr-chain permissions          # check the GitHub credential's permissions on the configured repo
pr-chain clean 970            # remove leftover worktrees (never --force)
pr-chain compare 74 --brief issue.md --command claude-sonnet-low --command claude-sonnet-medium --spend-limit 3
pr-chain janitor              # preview cleanup of finished worktrees; --apply removes eligible worktrees
pr-chain path                 # where the kit's own files live
```

`resume` takes every eligible parked PR. `--count N` limits the pass to N of them, lowest number first; interrupted runs come last. `--count 0` skips resume work.
A PR parked before its review (also `WAITING-CI`) is not reviewed inside the pass: `resume` looks at its checks once, marks the head whose checks have
finished, and the next free `auto` thread takes it. A free thread that knows no finished one looks at the parked pull
requests itself, because a `resume` pass can be busy with one pull request for hours (#902). A pull request that got a new
commit while it waited for a person is left to a free thread too. A free thread also
lands one that is still `READY` because its last save was lost (#918). With one thread, or with `--count`, `resume` runs the
review itself. A pass lands what is finished before it retries an interrupted run (`RECOVERY-RETRY`) or a batch fixer.

`--main` selects the Git revision used for history-based follow-up statistics. Its value is passed after Git's end-of-options marker, so a flag-like value cannot broaden the history to all refs.

The background loop passes over a `bug` issue until its description has reproduction steps or names the cause: a line or heading starting with `Steps to reproduce`, `Reproduce`, `Reproduction`, `Repro:`, `Cause` or `Root cause`. It adds `status/needs-repro` so the issue board shows why it was skipped, then removes the label and picks the issue up on a later pass once one of these headings is added. The bug report form asks for reproduction steps or a cause under `Steps to reproduce or root cause`. Other issues are not affected, `pr-chain issue N` still builds, and generated main-red reports are exempt.

Automatic issue selection also checks GitHub's native **Blocked by** relationships. An open blocker keeps an issue out of automatic selection even when it has an eligible label. Selection reads a bounded dependency summary for the configured repository, using the existing issue-list limit of up to 1,000 pages; it includes cross-repository blockers visible to the controller. A missing count skips that issue; an unreadable or incomplete summary skips candidates in that scan. The selector logs the reason and retries on a later lap. A blocker counts as satisfied only when its native issue state is closed; a ready label or a newly opened PR is not evidence that it closed or merged.

Projects can opt individual issues into readiness-label reconciliation by applying the configured `dependency_managed_label` (default `status/dependency-managed`) and `dependency_blocked_label` (default `status/blocked-by-dependency`). Apply the blocked label when the issue should become ready after its native blockers close. Once the last blocker is closed, the normal shared issue claim is acquired and verified; the selector then removes only the configured dependency-blocked label and adds `status/ready-for-agent` if needed. This label pair does not clear any other configured blocked label, human or triage hold, assignment, active PR, or shared claim. Keep those labels in `blocked_labels`. The selector does not create an approval label or treat dependency closure as approval.

### Upgrading from a pr-chain.toml

An install that still has a `pr-chain.toml` upgrades with no manual step, from the board's **Upgrade** button or
`pr-chain updates`. The first start of the new release converts the file once:

- The configuration folder is written to `config/` beside the `pr-chain.toml`, and validated before it appears. A file
  that does not convert leaves nothing behind and the start fails with the validation error.
- `PR_CHAIN_CONFIG` and service units can keep naming the `pr-chain.toml`. The release follows it to `config/config.json`.
  The `pr-chain.toml` is not read again: edit the files in `config/`.
- `models.json`, `commands.json` and `profiles.json` beside the old models file become the one `config/models.json`;
  `providers.json` is copied separately to `config/providers.json`. A profile that named only some roles gets the
  other roles from the current models.
  A pricing override (`rates.json`) beside the old models file is copied into `config/`.
- Edited prompts, and the file that `field_guide` in the `project` section names, are copied into `config/prompts/`.
- New empty work and worktree folders, `config-work/` and `config-wt/`, are created beside `config/`. The old folders
  are left untouched. `exclude.txt`, `exclude-issues.txt`, `NO-BUILD`, `STOP` and `board-config.json` are copied into
  the new work folder, so held pull requests stay held.
- Pull requests parked for a person (`NEEDS-PERSON`, `STUCK`, `POLICY-HOLD`, or stopped by the operator) keep their
  saved state and stay parked.
- Saved state of every other open pull request is not carried over: the chain reviews it again, and an approval a
  person gave under the old release has to be given again.

`pr-chain migrate-config OLD.toml NEW_DIR` runs the same conversion into a folder of your choice.

`compare` runs one issue brief with at least two named model/effort commands. Each supported Claude invocation gets the
USD spend cap separately, including when Claude is invoked by an absolute path. Codex commands are rejected because
Codex cannot enforce a per-run spend cap. Each run starts
from the current clean checkout on its own local branch. The command prints available
cost and token usage, elapsed time and process outcome, then keeps the worktrees, logs and `results.json` for inspection.
Test and review results say `not run` in this build slice. The command does not publish or merge branches; remove
retained worktrees with `git worktree remove` and branches with `git branch -d` when finished.

- `run <pr>` without `--land` stops at `READY`. `--dry-run` launches nothing.
- The report excludes zero and negative ledger PR IDs from PR totals; those rows are counted as non-PR keys.
- Compute estimates are opt-in. Set `[compute] enabled = true`, choose an `instance_type`, and set `storage_gb` in
  `pr-chain.toml`; edit `chain/compute-rates.json` with `hourly_usd` per instance type and
  `storage_usd_per_gb_hour`. The Spend page shows model and compute estimates separately. Missing or invalid prices
  are shown as unknown. These estimates cover agent runtime and allocated storage only; they do not represent a bill.
- A report lookback extending beyond the supported calendar range is treated as unbounded, including for project exports.
- Project exports use only ledger data. `--since` limits the exported agent runs; older ledger rows still provide issue, outcome and rework context for those runs. An issue-builder agent row with an `i<n>` key inherits the PR and final outcome when a build row links that same attempt to a PR. Missing, negative, or unusably large numeric cost and effort values, plus missing size and effort estimates, are labeled `unknown`; malformed issue keys remain unassociated. CSV is suitable for spreadsheets and Markdown is a readable summary.
- `auto` takes the first free PR; with none it builds the first free issue into a DRAFT PR; with none it
  scouts. `--count 0` returns without starting an auto cycle. A `NO-BUILD` file in the work folder switches
  issue building off.
- Before a fresh issue build, a review agent compares the issue with the current code and GitHub history. It closes
  issues it identifies as fixed, superseded, or fully duplicated after posting its explanation and evidence. If an
  open PR covers the issue, the chain waits and reconsiders when that PR closes. A failed or invalid review stops
  the build. The shared workflow's `shared_build.settings.preflight` selects the model role and enables the check.
  Existing shared configurations need the `issue-preflight` prompt and the `shared_build` outcome routes from the
  current workflow before enabling new issue builds.
- `simulate-spend` estimates a batch from local recorded agent runs. Model flags match exact ledger model names;
  without a flag, runs from any model are pooled. Each issue is modeled as one build, the chosen review rounds,
  one fix for each earlier review, and one gate. Low/high use the smallest/largest matching runs, and a metric
  needs at least three usable samples per stage or the total is shown as unknown. Effort scales recorded tokens,
  dollars and time by 0.75 (low), 1.0 (medium) or 1.5 (high). Parallelism changes elapsed time only. It is a
  planning estimate, not a charge or a live query of issue state.
- Each of the nine roles has a model setting. The `escalate` role judges fixer disputes and decides whether to allow more runs.
  The other roles are `review`, `fix`, `gate`, `ui`, `build`, `scout`, `redesign` and `addendum`.
- The CLI checks the stage flag first, then `PR_CHAIN_<ROLE>_MODEL`, then `role_models` in the manifest's models file,
  then the built-in default. Run `pr-chain models` with the loop's configuration to see the defaults and their sources.
  A `cmd:<name>` value selects an entry in `commands` in the same file. The command must contain `<brief.md>`.
  The board's Config page edits the stage settings, commands and profiles.
- The board's provider catalog in `providers.json` records subscription or per-token billing, per-model prices,
  and quota fallback order. A stage provider change checks the configured command with the executable's local `--version` and `--help` output, without sending a model request.
  A quota error can advance to the next configured provider; ordinary errors do not. Missing or old prices are
  marked unknown, and a run records the provider it used.

## Configuration reference

pr-chain has one way to run. Ownership of every issue and PR is recorded in GitHub, so one controller or several
can work the same repository. `pr-chain init` writes the configuration folder (`pr-chain init DIR` picks the place;
`--shared DIR` is the old spelling). The `[section]` names used throughout this guide are the top-level keys of that
folder's `settings.json`.
At the required CI checks prompt, paste a single-line JSON array when a check name contains a comma, for example `["package", "tests (ubuntu-latest, 3.14)"]`. Simple names can still be entered as a comma-separated list.
Run `pr-chain validate-config DIR/config.json` to check role coverage, prompt paths, graph dead ends
and ownership before work. Set `PR_CHAIN_CONFIG` to its `config.json`. This manifest has
`schema_version` set to 1. Its `files` map resolves the `settings`, `workflow`,
`models`, `prompts`, `github`, `approval`, `environments` and `security`
sections relative to the manifest. Model profiles define all nine roles, including
escalation. The board and CLI load prompts from the same referenced Markdown files.
Existing manifests can omit prompt files added in later kit releases.
Workflow limit values must be finite supported numbers (or `-1` where unlimited); oversized JSON integers are rejected as configuration errors.
When an older `workflow.json` omits a limit entry, the loader fills it from the current kit defaults in `chain/flow.json`.

For an isolated Codex worker, a ChatGPT workspace that supports Codex access
tokens can supply `CODEX_ACCESS_TOKEN` through the controller's service
environment. Add the variable name to `settings.agent.env_allowlist` or to the
stage's sandbox profile when it has its own allowlist. Keep the value in the
service's secret store. The worker receives this model credential through its
environment. The controller's GitHub credentials and Codex home remain outside
the worker. See [Codex access tokens](https://developers.openai.com/docs/enterprise/access-tokens).

In `workflow.json`, `parallel_services.checkpoint` controls how often the worker saves recoverable changes. Use `allow_untracked` for specific project-relative files or directories to include before Git tracks them. This is an explicit opt-in and can include ignored files. Use `exclusions` for additional path patterns. The default limits are 8 MiB per file and 64 MiB per checkpoint. The publisher checks unpublished commits as well as the working tree, including files committed and then removed. Its content scanner rejects known credential formats but ignores obvious repeated-character placeholders; use a varied token-shaped value when testing that rejection.

Each shared resume pass removes checkpoint branches for closed issues and PRs, and replaced branches for open resources, after the claim has been inactive for more than 24 hours with no pending write. It leaves the current checkpoint of an open resource and every claim branch intact. A pass lists the checkpoint namespace once, removes at most 50 branches in one push, and uses the listed object IDs as deletion leases. If a closed PR is reopened after its checkpoint was removed, the next claim starts without that checkpoint.

When a fixer advances the PR head before a run parks, final parking snapshots the new head and drops leftover uncommitted files from the finished stage. If the prior checkpoint is based on a commit outside the current branch, its commits that are not reachable from the new head are logged before the checkpoint is replaced. Final parking proceeds only when workflow state is pinned to the current PR head.

Pre-node visibility checks wait for a same-resource checkpoint or heartbeat post already in progress. A write left pending by another controller still needs provider reconciliation before the chain continues.

Comments and issue posts with unconfirmed outcomes stay pending for `timeline_retry_hours` (24 hours). Recovery checks their marker first; after that limit, work can resume while the marker and replayable body remain saved. The next publisher pass confirms a late post or retries it. While a post is pending, `pr-chain status` names its PR and says it is waiting on an unconfirmed GitHub post.

In the generated `github.json`, map the claim time, worker, heartbeat, checkpoint and PR number to issue field IDs belonging to the repository owner. The run ID and working branch have optional mappings. Use a `text` field for UTC millisecond timestamps to preserve every digit. The live sandbox recovered all 13 digits from its Text field. Its Number field accepted 42 but returned an error for the same kind of millisecond timestamp. The authoritative claim keeps its integer timestamp. Use `number` or `text` for PR numbers and `text` for the other values. A null ID skips that field. The controller updates only the mapped fields. After handoff the issue keeps its original claim timestamp and receives updates from the active PR. [Manage issue fields](https://docs.github.com/en/issues/tracking-your-work-with-issues/using-issues/adding-and-managing-issue-fields) and [issue field values API](https://docs.github.com/en/rest/issues/issue-field-values#add-issue-field-values-to-an-issue).

Run `pr-chain validate-config DIR/config.json --github-fields` with the controller’s GitHub credentials before rollout. It lists the fields visible on the configured repository, including their numeric IDs and types. Run it once to find the IDs, enter them in `github.json`, and run it again to verify the mappings. A configured field ID must be a positive integer; booleans are invalid. A missing ID, a type mismatch, or an unreadable repository fails validation. The command only reads GitHub. To verify write access, run the sandbox rehearsal and check the values on its issue after handoff. [Issue field values API](https://docs.github.com/en/rest/issues/issue-field-values#list-issue-field-values-for-an-issue)

Set `PR_CHAIN_ENVIRONMENT_ID` on each machine if you want a recognizable name in the worker field. Otherwise the controller generates an installation ID in its work directory. Heartbeats update the issue fields even between progress comments. Set `github.progress_update_interval_seconds` to control comment frequency. The controller creates each configured stage label the first time it needs it and leaves the settings of existing labels intact. For an installation-token publisher, set `github.publisher_app_slug` to the GitHub App's slug so a replacement controller can identify its posts and PRs. [GitHub labels API](https://docs.github.com/en/rest/issues/labels).

Set `runner.type` to `host` in the shared settings to use local CLI commands
and their existing sign-ins on Linux or macOS. The command gets the host tool
path, trust store, and stage environment. PR Chain still gives it a private
checkout and collects its stage outputs. Read-only roles retain the normal
platform review wrapper. This is an explicit mode for trusted local code.
Commands run as the host user and can access files and credentials that user
can read. Use the isolated runner for work that should lack that access.
An environment allowlist still applies if configured. A credential-only
allowlist does not preserve the host environment.

When a stage worker ends, PR Chain removes Docker containers whose bind-mount
sources are inside that worker's private folder. The startup sweep also removes
containers mounted from worker folders that no longer exist. Unrelated
containers, Docker images, and networks are left alone.

An isolated worker gets a brief in which every host path of a mounted folder is replaced with the path of its own copy, including a path followed by a comma, period, backtick or parenthesis.

On Linux, a local worker uses Bubblewrap. Linux and macOS controllers can also run workers inside Linux containers. For example, on an Apple silicon Mac, start Docker Desktop, make the worker image available locally, then set `runner.type` to `container` and `runner.image` to that image. Include the model CLI and its stage tools in the image. Before claiming work, the controller checks the Docker endpoint, server OS and local image. Each worker receives a private checkout, a copy of its stage output directory and the configured read-only inputs. Container execution requires a local Docker CLI and Unix socket. The supervisor removes the container on timeout or controller exit.

For per-stage outbound host restrictions on container workers, see [container egress profiles](RUNNERS.md#container-egress-profiles).

To see which machines are managing the repository, open the `environments` file named in the manifest. With the generated layout, run `jq '.records[] | {id, repository, status, last_seen_at_utc}' DIR/environments.json`. The controller refreshes its copy when it selects work and when it sends a heartbeat. The last-seen value is a UTC timestamp in milliseconds. A stale environment entry describes when that installation last registered. The claim on each issue or PR determines who may continue its work.
Release and parking retry a heartbeat from the same run. If finalization still fails while its claim remains active, the controller starts the persisted stale-observation clock immediately. On restart, it keeps a valid persisted clock and discards malformed, non-finite, out-of-order, or deadlines that do not match the configured stale interval.

When GitHub confirms a previously closed PR is open again, the shared picker considers it on every host, including the one that recorded its closure. The usual eligibility, operator-stop and ownership checks still apply.
If another worker claims a PR after an automatic worker selects it, that worker checks later rows from the same priority-ranked list before ending its turn. Within one priority, PRs without conflicts rank first. In each conflict group, a PR with no agent run comes first, then the PR whose last run is oldest. Offset-aware timestamps compare as absolute times; if a last run has no valid offset, served PRs follow ledger order.

After a refused landing (`LAND-STOPPED`), the controller records GitHub's last PR update time on the parked claim after posting its final checkpoint. Another host can retry the same head after a later PR update while the per-head landing budget allows it. A changed head goes back through review. Older remote claims without the timestamp can still wake on a changed head.

Controllers can have different checkout, worktree, Python, and GitHub CLI locations. Checkpoint recovery verifies the repository, issue or PR, run and saved contents. Models, prompt changes (including added, removed or renamed templates), required checks and other settings never block a resume; current settings apply to subsequent stages. `pr-chain adopt-checkpoint issue N` or `pr N` is only needed on releases before this change. The scheduler checks whether its runner is available before taking work. A missing runner leaves the job available to another controller.

Every key `pr-chain.toml` is read for (`chain/config.py`). Relative paths resolve next to the config file when
they exist there, else under the kit. `chain/tests/test_docs_coverage.py` fails when a key or section the code reads
is missing from this page or the README.

| Section | Key | Default | Meaning |
| --- | --- | --- | --- |
| `[repo]` | `slug` | unset | String `owner/name`; env `KIT_REPO` wins. Non-string values are rejected. |
| | `default_branch` | `"main"` | the branch PRs merge into |
| | `checkout` | `~/dev/repo` | a local checkout of `slug`, its default branch kept read-only; env `KIT_CHECKOUT` wins |
| | `python` | `<checkout>/.venv/bin/python` | interpreter with the repo's dev deps; env `KIT_PYTHON` wins |
| | `import_guard` | `""` | a module the fold imports to prove tests load it from the worktree, not the main checkout |
| | `src_globs` | `["packages/*/src", "src"]` | PYTHONPATH roots, globbed inside a worktree, for the fold's checks |
| | `rules_doc` | `"CONTRIBUTING.md"` | the repo rules every agent skims |
| | `run_prefix` | `[]` | prefix for the merge-time lint and test commands, `{wt}` = the worktree; empty = python |
| `[accounts]` | `authors` | `[]` | the chain only ever works on PRs these accounts opened |
| | `trusted` | `[]` | the only accounts that can approve or give feedback at the human gate |
| | `merger` | `""` | the gh account that merges and writes labels; env `KIT_MERGER` wins |
| | `approver_of` | `{}` | PR author to the non-author account named as approver; fallback `merger` |
| | `checks` | `[]` | required CI checks the chain waits for; env `KIT_CHECKS` (comma list or `json:[...]`) wins |
| `[paths]` | `work` | state folder `/work` | ledger, `prs/`, logs, claims, STOP, NO-BUILD; env `KIT_WORK` wins |
| | `worktree_root` | state folder `/wt` | stage worktrees; env `PR_CHAIN_WT_ROOT` wins |
| | `lane_root` | parent of `worktree_root` | where sibling lane worktrees live, for stale-lane detection |
| | `lane_status_dir` | unset | `<dir>/*<pr>*/STATUS.md` notes from other writers; a fresh one without DONE or BLOCKED keeps the PR off-limits |
| | `board_config` | unset | path of `board-config.json` (threads); unset = in the work folder |
| | `models_file` | the kit's `chain/models.json` | stage models; `commands.json` and `profiles.json` sit beside it |
| `[board]` | `allowed_hosts` | `[]` | extra Host header authorities accepted for board writes through a proxy or VPN; empty keeps the default loopback host |
| `[labels]` | `human_approved` | `"human-approved"` | the label that sends an `AWAIT-HUMAN` PR to CI and merge |
| | `blocked` | `[]` | issue labels the chain never builds |
| `[changelog]` | `forbidden` | `[]` | files no fixer or builder may edit (for example `CHANGELOG.md`) |
| | `fragment_dir` | `""` | a PR that closes an issue must add `<fragment_dir>/<issue>.<section>.md`; empty = no fragment required |
| `[ui]` | `enabled` | `true` | TOML boolean; `false` turns UI review off, and non-booleans are rejected |
| | `paths_regex` | `(\.tsx$\|\.css$\|\.html$)` | a diff touching these paths needs a UI review |
| | `proof_regex` | `frontend/tests/.+\.mjs$` | browser-proof test files the UI reviewer is told to run |
| | `frontend_dir` | `""` | the frontend folder; its `node_modules` is linked from the main checkout |
| | `build_dirs` | `["<frontend_dir>/dist"]` | folders the UI reviewer may write to build the frontend; the host UI stage also gets Vite caches in its private dependency copy |
| | `stamp_file` | `""` | a tracked file the UI stack stamps for its build; worktree cleanup restores it |
| | `stack_script` | unset | starts the app stack (`up` / `down`); unset = UI PRs end `STACK-DOWN` |
| | `shoot_script` | `chain/ui_shoot.py` | takes the screenshots |
| | `term_shots_script` | unset | terminal-screenshot helper for PRs that add tmux specs |
| | `playwright_browsers_path` | unset | browser cache for agents with a scratch HOME; unset = Playwright finds it |
| `[land]` | `mode`, `max_base_age_hours`, `merge_bot_wait_seconds`, `batch_branch_prefix` | see README, Batch landing | `"pr"` or `"batch"` landing; `max_base_age_hours` must be finite and nonnegative; `merge_bot_wait_seconds` is 0 to 900 and only for a repository whose own bot merges approved PRs |
| `[agent]` | `env` | `{}` | extra variables every stage agent gets |
| | `env_deny_prefixes` | `[]` | additional prefixes excluded from inherited child environments |
| | `env_allowlist` | unset | a list of names; when set, an agent sees only these names plus `env`; token-like values are dropped. Other types cause a configuration error |
| | `home` | `""` | `"per-stage"` = a fresh HOME per stage agent, removed after; empty = the parent's |
| | `require_sandbox` | `true` | must be a boolean; only `false` opts out and relies on the post-run clean-worktree check |
| | `recover_runs` | `false` | `true` records each local stage agent's process identity, so a chain run that crashes reattaches to a still-running agent or reuses its finished result instead of starting it again |
| | `sandbox_profiles` | `{}` | named sandbox settings for stage agents; each can set `writable`, `network`, `env_allowlist`, `home`, `permission_mode`, `backend`, and optional `egress_allowlist` of exact public host names matched to the TLS server name (container runner only; command stages only; RUNNERS.md has the shared-CDN limit) |
| | `stage_profiles` | `{}` | maps stage roles to names in `sandbox_profiles`; local profiles use Linux bubblewrap; egress profiles require the container runner; unlisted stages keep existing behavior |
| `[tripwire]` | `settings_file` | unset | a JSON settings file watched while an agent runs; damage to it stops every chain; unset = off |
| `[project]` | `field_guide` | unset | extra project rules appended to the agents' field guide |
| `[notify]` | `command` | `""` | pages you when the loop is down, called with one message argument; empty = off. The `notify` setting must be a table. |
| `[updates]` | `enabled` | `false` | opt-in stable release updates (see Stable release updates) |
| | `check_interval_hours` | `6` | hours between checks for new stable GitHub releases |
| | `drain_resume_minutes` | `20` | how long an upgrade that a person started, and that waits, still starts new `resume` passes; `0` starts none |
| `[dependencies]` | `authors` | `['dependabot[bot]', 'app/dependabot', 'renovate[bot]', 'app/renovate']` | bot logins treated as dependency-update PRs; they must also be authorized in `[accounts].authors` |
| | `land_policy` | `"major_human"` | after review and audit, auto-land minor, patch and digest bumps; hold major, same-version (`1.2` to `1.2.0`) and unknown bumps for a human. `"auto"` lands every bump unless `human_paths_regex` matches; `"always_human"` holds every bump |
| | `human_paths_regex` | `""` | optional regex over changed paths that always requires human approval for a dependency PR |
| `[tools]` | `gh` | `""` | the gh binary; empty = the first gh on PATH |
| `[limits]` | any `flow.json` limit | `flow.json` | overrides one limit, for example `prs_at_once = 12` |
| `[[merge_checks]]` | `name`, `match`, `cmd`, `timeout` | Python default | the fold's lint and test commands; `{files}` = matched files; `python-suite` runs only changed `test_*.py` scripts; none = ruff + pytest |
| `[runner]` | `type` | `"local"` | stage execution location: `local`, `container` or `ssh` |
| | `image` | required for `container` | container image with the agent CLI and tools |
| | `size` | `"default"` | container CPU count |
| | `tools` | `[]` | tools available in the container image |
| | `network` | `"default"` | container network name; with an egress profile this is the proxy sidecar's outbound network |
| | `runtime` | `"docker"` | Docker-compatible container CLI |
| | `hosts` | required for `ssh` | SSH config hosts available for stage work |
| | `per_host_limit` | `1` | maximum concurrent stages per SSH host |

## Loop and board

Check one copy of each is enough: `pgrep -fl "pr-chain-loop|pr-chain-board"`.

```bash
nohup pr-chain loop >> "<work>/logs/loop.log" 2>&1 &
nohup pr-chain board 8790 >> "<work>/logs/board.log" 2>&1 &
```

When a `STOP` request is active, the Board shows **Resume Loop** while the loop is running. It clears `STOP` so the
current loop can continue; when the loop is stopped, **Start Loop** clears the request and starts a new loop.

- The board binds directly to its configured address without resolving a fully qualified hostname at startup.
- Board writes accept `127.0.0.1:<board port>` by default. For a proxy or VPN, add each external
  authority (hostname or IP address and port as sent in the HTTP `Host` header) to `allowed_hosts` in `pr-chain.toml`,
  for example `[board]` followed by `allowed_hosts = ["board.example:8443"]`, then restart the board.
  Only list names you control; the proxy must forward the listed Host header. Origin and JSON checks still apply.
- While a new agent run is starting, the feed says “No agent output yet.” until its first transcript is written.
- Start the loop from a shell whose `python3` is your system interpreter, not an activated project venv.
- Each loop lap starts `resume` when a resume slot is due. A resume child advances ready parked PRs concurrently up
  to the configured thread count, with the shared claim guarding each PR; the loop then runs `pick` and starts
  `run <PR> --land` for free PRs up to the thread count, and starts `auto` if a slot is free and issue building is on.
  When no chain is running,
  the loop looks again after 20 seconds. When a PR runs again is decided by its rest back-off and per-head retry caps.
- When `[limits] max_open_prs` is reached for open PRs by configured chain authors, automatic selection skips new issues
  and uses a free slot for an eligible PR. Open PRs by unrelated authors do not count toward this limit. Existing
  issue-to-PR handoff retries remain eligible because they reuse an existing PR; the atomic reservation check still
  enforces the limit when schedulers select at the same time.
- The loop runs at most two `pr-chain resume` children and starts at most one every 180 seconds. Each child runs ready
  continuations up to the configured thread count. The second starts only
  while the first still works on a PR, for example while it waits on a fixer. A pass that only looks (no PR claimed
  yet) uses no thread. It says so with a lock on `<work>/resume-looking`, which ends with its process; without that lock it counts
  as working. If the free slot is on a cooldown
  after failures, the loop waits for it and does not use the other slot. Each child skips a PR whose work another
  process holds. The loop also starts `pr-chain batch-step` on its own 180-second cadence, even while both resume
  children are busy. The batch turn closes and plans batches under the `batch-step` lock. When the open batch ends, it
  reads the claims again before it plans the next one, so a PR that got ready during the merge goes in too. It leaves
  any long fixer or refresh chain for a normal resume pass. A GitHub rate limit prevents the turn from starting.
  Output goes to `<work>/logs/resume.log`, `<work>/logs/resume2.log`, and `<work>/logs/batch-step.log`.
- Threads: `<work>/board-config.json` `{"threads": 1..8}`, editable on the board. `pick` marks only
  `limits.prs_at_once` PRs free (set it with `[limits] prs_at_once` in `pr-chain.toml`); with 1, threads above 1 run nothing.
- Places: a pull request or issue holds one of the `limits.prs_at_once` places while a run works on it and while an open
  pull request is parked in `WAITING-CI` or has an unconfirmed GitHub write. Every other parked state gives the place
  back. A pull request that a person
  approved after its screenshots, at the head that has the approval, lands without a place when all are taken, and the log
  says so. After a new push it needs a place for its new review. Free threads take an approved pull request, like one whose
  checks have finished, before new issues; they do not wait for the `resume` pass.
- The board (pages `/`, `/prs`, `/issues`, `/spend`, `/wiki`, `/config`; JSON under `/api/`) never writes to GitHub.
  It skips valid JSON ledger lines whose top-level value is not an object, then continues reading later rows.
  The Pull Requests and Issues pages show a settled empty message after GitHub successfully returns no items for the selected state.
  The Board page shows the repository's open issue and pull request totals in its title.
  The Config page reports failed configuration requests and offers Retry; it also retries on its normal refresh.
  Pull request details include closing links and issue references in the description. A missing issue is flagged only when the definition-of-done gate exists on `origin/main`.
  Long chain notes on the Pull Requests and Issues pages start with a short preview; select “Show full note” to read or copy the complete text.
  On `/issues`, Accept issue (next to Build issue) runs `pr-chain accept N`: it adds `status/accepted` so the background loop builds the issue in its turn, instead of building it at once.
  On `/issues`, Build Failed filters failed builds, and search includes chain build status and its reason. Failed-build details explain the automatic retry triggers, retries remaining, and the `pr-chain issue N` manual command.
  Save Prompt on `/wiki` writes your copy in `prompts/` beside your config (old text in `prompts/.history/`);
  from a clone it edits `chain/prompts/` directly.
- While `/prs` and `/issues` load, the top line says when the data on the screen was read from GitHub, for example “Showing
  cached list from 5:03 PM while updating…”. Data from another day shows its date too.
- On `/prs`, a pull request with a live lock or claim owner shows “Locked” in the list and “PR lock active”
  in its details. This is a status snapshot; the board leaves locks and claims to the chain that owns them.
  To enable supervised stop, save-and-stop, and custom-message controls on Linux, set
  the `supervised_controls` key in `[agent]` to `true` after restarting every chain process sharing the work directory
  on this version. This requires user systemd and cgroup v2; other hosts leave it disabled. Agent messages
  are cooperative and can time out with an unknown outcome. Verified stops retain the stage worktree;
  failed cleanup leaves a durable claim hold. See [the control design](specs/72-board-locked-pr-actions.md)
  before enabling or recovering a held run.

![Pull Requests board showing an active PR lock](images/pr-lock-actions.png)

![Issues board filtering failed builds and showing retry guidance](images/issue-446-build-failed.png)
  When the prompt seed cache is invalid, seeding rebuilds it without overwriting existing prompt edits.

### Per-issue spend budgets

Budgets are opt-in with `[budgets] enabled = true`. Before an issue builder starts, the chain records an estimate using
the acceptance bullet count, named files, and configured effort tags. File paths followed by sentence-ending
periods, question marks, or exclamation marks are counted. The selected size and its basis are saved in the
issue state. `[budgets.overrides]` can set an issue number to `small`, `medium`, `large`, `extra_large`, or
`extra_extra_large`; without an override, the estimate is used. Size amounts default to $2/100k, $10/500k,
$25/1.25M, $50/2.5M, and $100/5M (USD/tokens).
The `sizes`, `tags`, and `overrides` tables under `[budgets]` in `pr-chain.toml` let organizations tune size amounts,
effort steps, and issue-specific size choices.
The built-in tags are `ui`, `tests:shallow`, `tests:normal`, `tests:deep`, `tests:extra_deep`, and
`tests:extra_extra_large`; their estimate steps are configurable under `[budgets.tags]`. Test-depth tags also
ask the builder for deeper or lighter regression tests. The `ui` tag asks for matching docs and screenshot proof;
the normal UI human approval gate still applies. These are starting values; tune them from your recorded spend
before enabling the feature.

At each agent stage boundary, the chain compares accumulated issue spend with both configured limits. If either known
total exceeds its budget, the PR ends `NEEDS-PERSON` with the spend, budget, and remaining stage in its reason. Unknown
actual cost stays unknown and cannot trigger the dollar limit. If an active limit cannot be checked because a run's
usage is unknown, the stage parks as `NEEDS-PERSON` for review. The `/spend` page shows issue actuals against budgets;
the open-issue summary estimates fetched open issues before work begins.

## Stable release updates

Releases come out nightly. `.github/workflows/nightly.yml` runs at 02:00 Mountain time (and on demand from the Actions tab): when `main` moved since the last `vX.Y.Z` tag and its full test suite passes, it publishes the next version as a GitHub release. The version is one patch step past the last tag, or the newer version `chain/migrations.json` declares for a planned minor or breaking release. Its notes are the `changes/` fragments added since the last release. The release commit only bumps `pr_chain_kit/__init__.py` and is reachable from its tag, not from `main`. PyPI publishing runs only from a hand-pushed tag and only when the repository variable `PYPI_PUBLISH` is `true`.

Updates default off and require an explicit managed installation. Ordinary checkouts, `uvx`, `uv tool`, and `pipx`
installs are unsupported for automatic replacement and remain untouched. Create a separate managed installation,
put its `bin/` directory on PATH, and point the loop/board service at that command:

```bash
pr-chain updates install ~/.local/share/pr-chain/managed
export PATH="$HOME/.local/share/pr-chain/managed/bin:$PATH"
pr-chain updates enable
pr-chain updates status
```

The destination must not already exist. If your existing setup uses `PR_CHAIN_CONFIG`, keep that environment value
for the managed command; a checkout-local `pr-chain.local.toml` is not copied into the managed release.

An enabled managed loop checks the latest stable GitHub release at most every `[updates] check_interval_hours` (default `6`).
Invalid, non-positive, or excessively large intervals fall back to six hours; positive intervals below one minute use one minute.
Even when `[updates] enabled = false`, managed loops and boards still perform check-only discovery (staging the release
into `<root>/releases/vX.Y.Z/` without switching `current`) so the board can display an upgrade banner.
Invalid and OS-out-of-range PIDs in saved loop heartbeats are treated as inactive and pruned during managed update checks.

- **Non-breaking releases:** When `[updates] enabled = true`, the loop activates and validates
  the release at once (rolling back automatically on validation failure) and keeps the existing `pr-chain.toml` intact.
  Every loop on the installation then restarts on the new version within one lap and takes its running jobs along: those
  end on the release they began with, new ones use the new release. No work stops. An upgrade that a person starts drains
  first: it waits until its repository's in-flight chains finish (`active_chains == 0`). Other repositories keep running,
  and `resume` and `batch-step` continue landing approved PRs meanwhile. A `resume` pass ends between two PRs then, and no
  new pass starts after `[updates] drain_resume_minutes` (default `20`), so the drain of a busy repository comes to an end. When `[updates] enabled = false`, the board shows an
  **Update Available** banner with an **OK, Drain & Upgrade** confirmation modal (and `/config` provides an **Updates**
  card to check on demand or toggle auto-updates).
- **Breaking releases:** Any release marked breaking in `chain/migrations.json`, any major version bump, or any release
  whose `chain/config.py` rejects the existing `pr-chain.toml` is held in `needs-migration` and is never auto-activated.
  The board pops up a **Config Migration Wizard** showing required configuration changes and optional new features,
  previews a unified diff of `pr-chain.toml`, saves a timestamped backup beside the configured path before applying the
  validated edit atomically, preserving inline comments on updated settings, and then drains and upgrades. If the config is a symlink, the edit updates its target and
  preserves the symlink.

Previous versions are retained for rollback. CLI controls: `pr-chain updates status`, `pr-chain updates check`
(stage & inspect without activating), `pr-chain updates upgrade` (drain and activate a non-breaking staged release),
`pr-chain updates cancel` (cancel an active drain before activation), `pr-chain updates enable`, and
`pr-chain updates disable`. See [the managed update spec](specs/17-managed-updates.md) for trust, coordination,
migration schema, recovery, and unsupported-platform details.
The status command treats loop heartbeat timestamps outside the supported range as stale, so an invalid timestamp
does not prevent status from completing.
Each action accepts only its documented arguments: `install` takes one destination directory and all other actions take
none; extra arguments show usage instead of running the action.

## GitHub reads and rate limits

Every `gh` process the chain, the loop and the board start goes through `chain/github.py` (`github.run`). It does two
things for every process on the host:

- Rate-limit guard. A rate-limit answer from GitHub blocks that account's budget (`core` for REST, `graphql` for
  GraphQL and `gh pr|issue list|view --json`) for every process on the host: until GitHub's reset for a used-up
  budget, for `Retry-After` seconds when GitHub sends it, else 60 s doubling up to 15 min. A block never ends
  sooner than 60 s from when it was set. While it lasts, gh is not started: a pr-chain command prints
  `RESULT: LIMITED until=<epoch>` and exits 75, the loop starts nothing and naps until the block ends, and the
  board keeps its last answers and shows `GitHub paused until HH:MM` in its header. A chain stopped this way ends
  `FETCH-FAILED` and the stop is not counted as a retry: the budget is the account's, so a PR can meet 50 limits at
  one head before one counts (an HTTP 5xx or a fold timeout gets 10). `doctor` gives one retry back to a PR that a
  release before this one parked at its retry cap because of a limit (a `limit-parked` row); a PR that the
  `chain/needs-person` label holds stays with the person.
- Conditional reads. The hot reads (open PRs, open issues, one PR, CI checks) are REST requests that carry the last
  answer's ETag. GitHub answers `304 Not Modified` when nothing changed, which counts against no rate limit. A head
  commit's file list is read once. Closing issues, review decisions and the open PRs' merge state come from one
  GraphQL query every 10 minutes per repo.

Where the state lives: the guard keeps one file per account and budget in `$XDG_STATE_HOME/pr-chain/gh-limit/`
(`~/.local/state/pr-chain/gh-limit/`, or `PR_CHAIN_STATE_DIR`), named by the account's login, never its token. The
read cache is `<work>/gh-cache/<account digest>/`; it never holds a diff or a patch. Both folders are private (0700).

- See it: `pr-chain status` and `pr-chain doctor` print each account's budget left or its pause (`github-paused`
  row). The loop reads `GET /rate_limit`, which is free, once a minute and logs each pause once.
- Who spends it: each account file counts this hour's calls per caller under `callers` (program and command, for
  example `pr-chain pr view`), and the previous hour's under `prev.callers`. Read the busiest key when loops sharing
  one account keep getting paused.
- Clear a pause by hand: only when you know GitHub lifted it, delete that account's file in `gh-limit/`. An early
  retry makes GitHub extend a secondary limit.
- A loop slot (a build or `resume`) that ends without a `RESULT` line twice in a row waits 30 s, then 60 s, up to
  10 minutes; `pr-chain status` shows the streak and its last line (`<work>/loop-slots.json`).
- Running the kit's tests on a host whose loops are live: set both `PR_CHAIN_STATE_DIR` and `XDG_STATE_HOME` to a
  throwaway folder. Some tests start child scripts with every `PR_CHAIN_` variable removed, and those children
  would otherwise write the live accounts' guard files.

## Guards

- Ours only: PRs whose author is not in `[accounts] authors` are never touched (`NOT-OURS`).
- One chain per PR (`<work>/locks/<pr>`) and one file-locked claim per PR. Every other command, `issue` and `scout` included, shares the `ops` lock. Each `auto` process holds its own `auto-<pid>` lock and each `resume` process its own `resume-<pid>` lock, so several can run at once.
- Agent timeout defaults to 60 minutes. On timeout the agent's whole process group is stopped. Set `[limits] agent_timeout_minutes = -1` to disable it.
- A PR can use at most `limits.max_agent_runs_per_pr` agent runs across all chain runs and heads (24 by default). At the cap, the model configured for the `escalate` role reads the PR's verdicts, folds and runs and decides: `CONTINUE` when reviewers keep finding new real problems or the runs went to main conflicts, host failures or flaky tests, which records an `agent-runs-granted` row (`by: escalation-agent`) for another `max_agent_runs_per_pr` runs; `ESCALATE` when the same finding keeps coming back or the PR needs a person's decision, which stops it at `NEEDS-PERSON` with the agent's reason. It never grants past `limits.agent_runs_ceiling` (48 by default); there the PR waits on a person. Override it for every PR in `pr-chain.toml` under `[limits]`. To let one capped PR continue, open it on the board's `/prs` page and use **Allow More Runs**: the board records an `agent-runs-granted` ledger row with that PR's new cap (runs used plus 6, 12 or 24) and removes `chain/needs-person`, so the next lap takes it again and stops it at the new cap.
- When a fixer disputes findings the chain wrote itself (tests red after merging main, red CI, a conflict, the merge gates) instead of changing code, the same escalation agent reads the findings, the fixer's evidence and the PR's history (`chain/prompts/escalate-dispute.md`). `CONTINUE` (a flaky test, a host failure, a failure outside the PR) runs the next round with the fixer's evidence; `ESCALATE` stops it at `NEEDS-PERSON` with the agent's reason. Each decision is an `escalation` ledger row with `kind: dispute`.
- The `agent_calls` budgets in `flow.json` are instructions in agent prompts, not enforced call counters. For these budgets and the agent timeout, use `-1` for unlimited or a nonnegative number; other negative and non-finite values are rejected. `CHAIN_AGENT_TIMEOUT` overrides the timeout in seconds and follows the same rule.
- Daily agent-token limiting defaults off in the template; `pr-chain init` enables a 500,000-token daily cap for new configs. Set `[limits] daily_token_cap = -1` to disable it; other negative values are rejected. The cap uses agent result usage recorded in the work ledger; if today's usage is absent or unreadable while the cap is enabled, the chain stops before starting another agent. An already-running agent may finish above the cap.
- A head someone else pushed is left alone for a five-minute quiet period by default, so follow-up commits can land before the chain picks it. `limits.head_min_age_minutes` in `flow.json` controls the wait; `pick` and the round-cap reason show the configured age.
- The tripwire (when `[tripwire] settings_file` is set): every setting in that file is snapshotted before
  and after each agent as names and digests, never values. It stops every chain only on damage: the file
  gone or unreadable, a setting removed, or a credential/endpoint/repo setting changed. Any other edit is
  recorded. Compare the TRIPWIRE ledger row with `<work>/backup/` before removing STOP.
- Agents get no GitHub credentials and a scratch HOME. No force push, no rebase, no admin merge, never
  `gpt-6-astra`.
- Agents and commands run from a stage worktree use a private temp folder beside that worktree. An existing symlink at that
  temp folder is rejected; fresh stage setup removes the link itself. Removing the worktree removes the temp folder too;
  `pr-chain doctor` reports when system temp usage is above 80%.
- `<work>/exclude.txt` lists PRs that `pick`, `resume`, and batch landing skip, one per line as `<pr> <reason>` or
  `branch:<prefix> <reason>` to skip every PR whose head branch starts with that prefix. Resume logs the exclusion and
  leaves the PR's waiting state unchanged. A listed PR that only waits for its CI checks also
  gives up its `prs_at_once` place, and asks for one again when the line is removed.
- A finished chain removes its worktrees and code indexes; `pr-chain doctor` runs the same sweep by hand.

### Recovering a stage after a controller crash

Recovery is off by default. Set `[agent] recover_runs = true` to save a `run.json` beside each stage's output. It records
the host/container identity, runner-template digest, checkout and agent process session. When the controller restarts on
the same environment, it waits for the agent's inherited stage lock and reuses its result instead of launching the stage again. If the old process is gone,
it starts a replacement using the same configured runner template and logs that recreation. Stage work remains in the
stage worktree under the configured worktree root, outside the agent process. The current runner executes on the local
host; remote container lifecycle management requires a runner that exposes those operations. If no agent timeout is
configured, recovery waits up to 60 seconds for the inherited lock before reporting a timeout. An attempt-scoped
`exit.json` records the actual process exit status; a result event in the agent log alone does not prove success.
When an exit record is missing or belongs to another attempt, recovery does not reuse it. Older in-flight records
without an attempt ID cannot prove an exit status and may be recreated after their lock is released.

## Editing the code

1. Edit `bin/pr-chain` on a branch; a chain already running keeps the code it started with.
2. Run the tests (`for t in chain/tests/test_*.py; do python3 -B "$t"; done`, then `python3 -m pytest -q $(python3 -B chain/check_test_discovery.py)` for the pytest-only modules; scratch git repos, no agents, no GitHub login).
3. `pr-chain` edits need no restart. `pr-chain-board` edits need a board restart. `pr-chain-loop` edits
   apply only after a loop restart.
4. Prompt files are read fresh for every agent launch. Never add a new `{{NAME}}` placeholder while a
   chain runs: old code does not fill it, `render()` raises, and that chain's next stage dies. Land the
   code that passes the key first, or use a plain marker line the new code replaces.
5. Verdict parsers read fixed spots: verdict files have the word on line 1, and `head`, `Findings:`,
   `Follow-up:` blocks start at the left edge; report files have the word on the LAST line.

## Never

- Never run `pr-chain stop`, kill a chain or the loop, or create the STOP file unless the owner said to.
- Never print an `err.txt` or a Codex rollout file whole; they can hold a session token inside a URL.
- Never push to a branch the chain owns while its status is `running`.
- Never move a chain PR forward by hand: no skip flags over a UI FAIL, no editing STATE.json or verdict
  files. A PR that stalls is a chain bug: fix the brief or the script, then rerun.

### Board actions and activity

The Issues and Pull Requests lists cache previously viewed details in the browser tab and refresh them in the background. They also prefetch listed items with limited concurrency. The board's 24-hour activity shows merged PRs from GitHub and locally recorded issue starts and completed PR runs; older issue starts are estimated from completed builder durations when available.

The board's pick button reads the next eligible PRs. Per-item buttons can start an issue build, run a PR chain, or invoke the landing path; landing can approve and merge, and prompts for confirmation. The action result and exit code appear in the board, with logs under `work/logs/board-actions/`. Built-in actions require a standalone configuration file; a host-configured board cannot safely pass its in-memory settings to a separate chain process.

To add a custom button, add an `actions` array under `[board]` in `pr-chain.toml`, using `[[board.actions]]` tables with a unique `id`, human-readable `label`, `scope` (`global`, `pr`, or `issue`), and an `argv` array. Commands run in the target checkout when a person clicks and confirms the button. Arguments are passed directly, without shell expansion; a whole argument can be `{pr}` or `{issue}` for the matching scope. For example, `argv = ["./scripts/prepare-release.sh"]` runs an operator-provided release preparation script. Restart the board after changing configuration.

### Failed and Blocked Issue Builds

When an issue build ends `BUILD-FAILED` or `BLOCKED`, the chain posts a comment on the issue with the state, the reason,
the branch if there is one, and how to retry. It posts once for each distinct state and reason. A dry run posts nothing.

A build that ends `BLOCKED cannot reproduce` also closes the issue as not planned. The closing comment lists what the
builder tried (its `Checks run`) and what it could not try (its `Not done`). Reopening the issue puts it back in the queue.
A generated main-red report is the exception: it stays open for the retry described below.

The loop does not pick a `BUILD-FAILED` or `BLOCKED` issue again, with one exception described below. To retry any such
issue by hand, fix or clarify what the reason names, then run `pr-chain issue <N>`. Issue building must be on
(no `NO-BUILD` file in the work folder).

The loop can pick a `BUILD-FAILED` issue again by itself when all of these hold:

- The issue has been reconsidered fewer than 2 times.
- At least 15 minutes have passed since the failure.
- The issue title or body changed since the build. A legacy failure without a text fingerprint also qualifies when
  GitHub reports any issue update after the failure.

A `cannot reproduce` failure also qualifies when the default branch moved and the issue is an unedited generated
main-red report whose failed run is explained by cancelled jobs while CI passed on the current default-branch head.
For a failure without a text fingerprint, this base-change path is available only within 24 hours of the failure.

Existing PRs, branches, assignments and blocked labels still prevent automatic selection. In shared mode the matching
claim must also be confirmed before waking.

On an explicit shared issue retry, a verified claim that already owns a pushed branch without a pull request resumes
from that branch and continues the build.

For an unchanged generated main-red report, the builder checks the linked same-repository Actions run and commit, and requires a successful push run for the current base. If the failed `ci/tests` aggregate is explained solely by a job cancelled before runner assignment, it records `BUILD-FAILED` with both run links and leaves the issue open. The cancellation reason itself remains unknown. Failed test jobs, incomplete job data, other cancellations and mismatched runs retain the normal review and build path.

### Builder launch failures

A builder that exits quickly without a report or commits is recorded as `BUILD-ERROR` when it fails to start. The issue becomes eligible for selection again after a 15-minute cooldown. Errors before any agent tool call are treated the same way.

Any failed issue build can be reconsidered twice after a 15-minute cooldown when the issue title or body changes. Legacy states without a text fingerprint can wake on any GitHub issue update after the recorded failure time. A base change alone qualifies only for a generated main-red report whose current-base CI and cancelled-job evidence confirm the report is incomplete. Legacy states without a text fingerprint qualify for that base-change path only within 24 hours of the failure. Existing PRs, branches, assignments and blocked labels still prevent automatic selection. In shared mode the matching claim must also be confirmed before waking. Use `pr-chain issue N` for an explicit retry after addressing another failure.

For an unchanged generated main-red report, the builder checks the linked same-repository Actions run and commit, and requires a successful push run for the current base. If the failed `ci/tests` aggregate is explained solely by a job cancelled before runner assignment, it records `BUILD-FAILED` with both run links and leaves the issue open. The cancellation reason itself remains unknown. Changed issue text can wake the report after the cooldown, within the same retry cap. Failed test jobs, incomplete job data, other cancellations and mismatched runs retain the normal review and build path.

Doctor reports `build-broken` when the last three completed builds each ended in under a minute without a report. It sends the first recorded agent error through the configured `[notify]` command once, and can page again after the pattern clears. Doctor also migrates legacy `BUILD-FAILED` / `NO-REPORT` issue states when the ledger confirms a short run; the issue picker applies the same migration on demand.

When a retryable error reaches the per-head retry cap, investigate the stop reason and use **Reset Retries** on the pull request’s `/prs` page to let that head run again. The board removes `chain/needs-person` when necessary. If applying the label failed, the chain retries it on a later lap; the board action remains available in the meantime. This retry counter is separate from the PR-wide agent-run limit and **Allow More Runs**.

## Recovery matrix (contributors)

`chain/flow.json` lists every end state. `chain/tests/test_recovery_matrix.py` reads that list and fails until each end
state has one row: a recovery proof (the test that reaches the state and the test that shows the chain taking the work up again), an
exit reason, or a filed gap. A change that adds an end state adds its row in the same change. Every test a row names
must live in a `test_*.py` file that CI runs.

## Tuning settings

Every count, cap, wait and time limit outside `[limits]` is a `[tuning]` setting (`settings.tuning` in the shared JSON configuration). An unknown name, a wrong type or an out-of-range value stops the command with one line that names the setting. A command-line `--count` wins over the two `_prs_per_pass` settings. Changing these does not change the checkpoint fingerprint, so parked work stays resumable. A running loop or board reads them when it starts, so restart it after a change.

| Setting | Default | Range | Unit | Meaning |
|---|---|---|---|---|
| `auto_prs_per_pass` | 1 | 0 to 1000 | pull requests | pull requests one `auto` command takes (--count wins) |
| `resume_prs_per_pass` | -1 | -1 to 1000 | pull requests | parked pull requests one `resume` pass takes; -1 = every one (--count wins) |
| `resume_processes` | 2 | 1 to 8 | processes | resume commands the loop runs at once; a second starts only while the first is busy |
| `transient_retry_cap` | 10 | 0 to 1000 | times | temporary failures at one head that do not use a retry |
| `rate_limit_retry_cap` | 50 | 0 to 1000 | times | GitHub rate limits at one head that do not use a retry |
| `issue_reconsider_cap` | 2 | 0 to 100 | times | times a closed or waiting issue is reconsidered |
| `batch_land_tries` | 2 | 1 to 100 | tries | failed lands of one batch commit before the batch closes |
| `batch_red_cap` | 2 | 1 to 100 | batches | red batches of one for one head before the pull request rests |
| `batch_strike_cap` | 2 | 1 to 100 | closes | repeating batch closes at one head before the pull request rests |
| `fix_agents_estimate` | 4 | 1 to 1000 | agents | fix agents the merge-flow estimate assumes |
| `ci_minutes_estimate` | 7.2 | 0 to 10000 | minutes | one CI run, for the merge-flow estimate |
| `fix_minutes_estimate` | 8.4 | 0 to 10000 | minutes | one fix agent run, for the merge-flow estimate |
| `open_pr_scan_limit` | 1000 | 1 to 100000 | pull requests | open pull requests the merge-flow view reads |
| `batch_pr_scan_limit` | 500 | 1 to 100000 | pull requests | open pull requests a batch landing reads |
| `ready_pr_scan_limit` | 200 | 1 to 100000 | pull requests | open pull requests the repair pass reads |
| `pick_pr_scan_limit` | 100 | 1 to 100000 | pull requests | open pull requests `pick` reads |
| `pick_issue_scan_limit` | 500 | 1 to 100000 | issues | open issues `pick` reads |
| `open_issue_scan_limit` | 400 | 1 to 100000 | issues | issues the scout and duplicate checks read |
| `link_scan_max_pages` | 20 | 1 to 1000 | pages | pages of 100 read for pull request to issue links |
| `hot_file_commits` | 8 | 1 to 100000 | commits | a file in more commits than this links no follow-up fix |
| `followup_days` | 14 | 1 to 3650 | days | a fix on main this soon after a merge counts as a follow-up |
| `finding_history_limit` | 15 | 1 to 1000 | findings | earlier findings given to an agent |
| `repeated_findings_limit` | 5 | 1 to 1000 | findings | repeated findings given to an agent |
| `error_tail_chars` | 3000 | 100 to 1000000 | characters | end of a failed check's output that is kept |
| `build_rest_max_hours` | 8 | 1 to 720 | hours | longest rest after repeated build failures of one issue |
| `gh_retry_first_wait_seconds` | 10 | 0 to 3600 | seconds | wait before the second try of a failed GitHub read |
| `gh_retry_second_wait_seconds` | 30 | 0 to 3600 | seconds | wait before the third try of a failed GitHub read |
| `git_retry_first_wait_seconds` | 1 | 0 to 3600 | seconds | wait before the second try of a failed remote git read or push |
| `git_retry_second_wait_seconds` | 3 | 0 to 3600 | seconds | wait before the third try of a failed remote git read or push |
| `timeline_retry_hours` | 24 | 1 to 8760 | hours | age at which a comment or issue post GitHub never confirmed is sent again |
| `gh_list_cache_seconds` | 60 | 0 to 3600 | seconds | how long a list of pull requests or issues is shared |
| `gh_read_cache_seconds` | 15 | 0 to 3600 | seconds | how long one GitHub read is reused |
| `gh_links_cache_seconds` | 600 | 0 to 86400 | seconds | how long issue links and merge-flow reviews are reused |
| `gh_merge_state_cache_seconds` | 120 | 0 to 3600 | seconds | how long a pull request's merge state is reused |
| `gh_unknown_merge_retry_seconds` | 30 | 0 to 3600 | seconds | age at which an unknown merge state is read again |
| `build_error_cooldown_seconds` | 900 | 0 to 604800 | seconds | rest after a build error before the issue is tried again |
| `legacy_reconsider_window_seconds` | 86400 | 0 to 31536000 | seconds | age window for reconsidering issues saved by an old version |
| `ci_rerun_wait_seconds` | 90 | 0 to 3600 | seconds | wait after a CI rerun before the checks are read |
| `ci_poll_seconds` | 60 | 1 to 3600 | seconds | gap between CI status reads |
| `ci_wait_minutes` | 45 | 1 to 1440 | minutes | longest wait for CI to finish |
| `loop_idle_seconds` | 20 | 1 to 3600 | seconds | loop pause when nothing is free |
| `loop_busy_wait_seconds` | 10 | 1 to 3600 | seconds | loop pause while chains are running |
| `resume_gap_seconds` | 180 | 0 to 86400 | seconds | shortest gap between two resume starts |
| `batch_gap_seconds` | 180 | 1 to 86400 | seconds | gap between two batch steps inside one long resume pass |
| `slot_backoff_first_seconds` | 30 | 0 to 86400 | seconds | first wait of a loop slot that ends with no result twice; it doubles |
| `slot_backoff_max_seconds` | 600 | 0 to 86400 | seconds | longest such wait |
| `janitor_interval_seconds` | 3600 | 0 to 604800 | seconds | gap between worktree clean-ups |
| `quiet_stage_minutes` | 45 | 1 to 10080 | minutes | a running stage this long without change is reported |
| `lane_status_fresh_hours` | 3 | 0 to 8760 | hours | a lane STATUS.md younger than this keeps its pull request off-limits |
| `stale_work_hours` | 24 | 1 to 8760 | hours | an abandoned worker folder this old is removed |
| `github_secondary_first_wait_seconds` | 60 | 1 to 86400 | seconds | first block after a secondary rate limit with no Retry-After |
| `github_secondary_max_wait_seconds` | 900 | 1 to 86400 | seconds | longest such block |
| `github_min_block_seconds` | 60 | 1 to 86400 | seconds | shortest GitHub block |
| `github_corrupt_block_seconds` | 60 | 1 to 86400 | seconds | block used when the saved block cannot be read |
| `github_low_water_fraction` | 0.1 | 0 to 1 | fraction | share of the GitHub budget below which the chain slows down |
| `label_retry_seconds` | 3600 | 1 to 604800 | seconds | gap before a label that did not show is sent again |
| `lock_wait_seconds` | 60.0 | 0 to 86400 | seconds | wait for a recovery lock when no other limit applies |
| `heartbeat_retry_seconds` | 30.0 | 1 to 3600 | seconds | gap before a failed heartbeat is tried again |
| `ownership_wait_seconds` | 60.0 | 1 to 60 | seconds | longest wait for an ownership heartbeat or in-flight provider write |
| `pending_effect_poll_seconds` | 1 | 0.01 to 60 | seconds | gap between reads while waiting for an owned provider write |
| `environment_refresh_seconds` | 900 | 1 to 604800 | seconds | gap between environment registry refreshes |
| `environment_stale_seconds` | 2700 | 1 to 604800 | seconds | age at which an environment counts as gone |
| `board_cache_seconds` | 60 | 0 to 3600 | seconds | how long the board reuses diffs, counts and price data |
| `board_detail_cache_seconds` | 45 | 0 to 3600 | seconds | how long the board reuses one pull request or issue detail read |
| `board_list_cache_seconds` | 90 | 0 to 3600 | seconds | how long the board reuses issue lists and related pull request reads |
| `board_spend_cache_seconds` | 600 | 0 to 86400 | seconds | how long the board reuses spend indexes and budget preview issues |
| `board_table_cache_seconds` | 5 | 0 to 3600 | seconds | how long the board reuses its main table |
| `board_pick_cache_seconds` | 180 | 0 to 3600 | seconds | how long the board reuses the pick list |
| `board_stale_max_seconds` | 600 | 0 to 86400 | seconds | oldest saved GitHub answer the board shows first |
| `board_settled_checks_cache_seconds` | 600 | 0 to 86400 | seconds | how long the board reuses finished check results |
| `price_table_max_age_seconds` | 86400 | 60 to 2592000 | seconds | age at which the board refreshes model prices |
| `price_table_retry_seconds` | 3600 | 60 to 604800 | seconds | gap between price refresh tries |
| `price_age_warning_days` | 30 | 1 to 3650 | days | age at which the board warns that prices are old |
| `git_timeout_seconds` | 60 | 1 to 86400 | seconds | time limit for local git commands that do not set their own |
| `git_push_timeout_seconds` | 300 | 1 to 86400 | seconds | time limit for a git push |
| `command_timeout_seconds` | 300 | 1 to 86400 | seconds | time limit for a command with no limit of its own |
| `gh_call_timeout_seconds` | 300 | 1 to 86400 | seconds | time limit for a GitHub call with no limit of its own |
| `gh_quick_timeout_seconds` | 30 | 1 to 86400 | seconds | time limit for a small GitHub call |
| `gh_auth_timeout_seconds` | 20 | 1 to 86400 | seconds | time limit for reading the GitHub token and permissions |
| `gh_api_timeout_seconds` | 60 | 1 to 86400 | seconds | time limit for a single GitHub API read |
| `gh_diff_timeout_seconds` | 90 | 1 to 86400 | seconds | time limit for the board reading a diff |
| `gh_log_timeout_seconds` | 120 | 1 to 86400 | seconds | time limit for reading one CI job log or asking for a rerun |
| `gh_slow_timeout_seconds` | 180 | 1 to 86400 | seconds | time limit for reading a whole CI run log or all pull requests |
| `npm_install_timeout_seconds` | 900 | 1 to 86400 | seconds | time limit for npm ci |
| `node_check_timeout_seconds` | 30 | 1 to 86400 | seconds | time limit for checking installed frontend modules |
| `fold_timeout_floor_seconds` | 900 | 1 to 86400 | seconds | shortest total time limit for the merge checks |
| `fold_timeout_overhead_seconds` | 120 | 0 to 86400 | seconds | extra time allowed after merge checks for fold command overhead |
| `merge_check_timeout_seconds` | 900 | 1 to 86400 | seconds | time limit for a merge check that names none |
| `quick_build_failure_seconds` | 60 | 0 to 3600 | seconds | a builder that ends sooner than this with no report counts as broken |
| `process_term_grace_seconds` | 30 | 1 to 3600 | seconds | wait after asking a chain to stop, before it is killed |
| `branch_update_wait_seconds` | 60 | 5 to 3600 | seconds | wait for GitHub to update a fork's branch |
| `branch_update_poll_seconds` | 5 | 1 to 60 | seconds | gap between checks while GitHub updates a fork branch |
| `github_budget_poll_seconds` | 60 | 1 to 3600 | seconds | gap between the loop's reads of the GitHub budget |
| `container_start_wait_seconds` | 8 | 1 to 3600 | seconds | wait for the egress proxy container to be ready |
| `container_probe_timeout_seconds` | 1 | 1 to 60 | seconds | time limit for one socket check while waiting for the egress proxy |
| `land_timeout_seconds` | 1500 | 1 to 86400 | seconds | time limit for landing one pull request |
| `term_shots_timeout_seconds` | 1800 | 1 to 86400 | seconds | time limit for terminal screenshots |
| `ui_stack_timeout_seconds` | 1200 | 1 to 86400 | seconds | time limit for starting the UI stack |
| `janitor_timeout_seconds` | 120 | 1 to 86400 | seconds | time limit for the worktree janitor's git commands |
| `process_scan_timeout_seconds` | 60 | 1 to 86400 | seconds | time limit for listing processes and folder sizes |
| `report_timeout_seconds` | 120 | 1 to 86400 | seconds | time limit for one report command |
| `board_pick_timeout_seconds` | 120 | 1 to 86400 | seconds | time limit for the board's pick command |
| `http_timeout_seconds` | 60 | 1 to 86400 | seconds | time limit for the board's price download |
| `agent_probe_timeout_seconds` | 8 | 1 to 3600 | seconds | time limit for testing an agent command on the board |
| `signing_timeout_seconds` | 10 | 1 to 3600 | seconds | time limit for signing a GitHub App token |
| `remote_cleanup_timeout_seconds` | 30 | 1 to 3600 | seconds | time limit for removing files on a remote runner |
| `agent_start_timeout_seconds` | 10 | 1 to 3600 | seconds | time limit for starting or stopping an agent service |
| `service_query_timeout_seconds` | 5 | 1 to 3600 | seconds | time limit for querying or waiting on an agent service |
| `worker_scan_timeout_seconds` | 5 | 1 to 3600 | seconds | time limit for checking whether an old worker is alive |
| `container_command_timeout_seconds` | 15 | 1 to 3600 | seconds | time limit for a container command |
| `container_cleanup_timeout_seconds` | 8 | 1 to 3600 | seconds | time limit for removing containers and networks |
| `container_logs_timeout_seconds` | 10 | 1 to 3600 | seconds | time limit for reading container logs |
| `container_worker_timeout_seconds` | 3600 | 1 to 604800 | seconds | time limit for a container worker given none |
| `worker_stop_timeout_seconds` | 25 | 1 to 3600 | seconds | time limit for stopping a worker |
| `checkpoint_stop_timeout_seconds` | 5.0 | 1 to 3600 | seconds | wait for the checkpoint thread to stop |
| `ui_screenshot_desktop_width_pixels` | 1440 | 320 to 7680 | pixels | width of the desktop screenshot viewport |
| `ui_screenshot_desktop_height_pixels` | 900 | 240 to 4320 | pixels | height of the desktop screenshot viewport |
| `ui_screenshot_tablet_width_pixels` | 820 | 320 to 7680 | pixels | width of the tablet screenshot viewport |
| `ui_screenshot_tablet_height_pixels` | 1180 | 240 to 4320 | pixels | height of the tablet screenshot viewport |
| `ui_screenshot_phone_width_pixels` | 390 | 320 to 7680 | pixels | width of the phone screenshot viewport |
| `ui_screenshot_phone_height_pixels` | 844 | 240 to 4320 | pixels | height of the phone screenshot viewport |
| `ui_screenshot_load_wait_milliseconds` | 1500 | 0 to 60000 | milliseconds | wait after a UI route loads before taking a screenshot |
| `ui_screenshot_theme_wait_milliseconds` | 300 | 0 to 60000 | milliseconds | wait after changing the screenshot theme |
