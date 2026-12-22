# Starter pack: the CI/CD setup pr-chain expects on the target repo

Everything here is generic: copy the pieces you want into your repo's `.github/`, `scripts/`, `changes/`
and `docs/specs/`, replace the PLACEHOLDER / YOUR-ACCOUNT / OWNER/REPO markers, and switch on the repo
settings named at the bottom. These files came from a production repo that runs pr-chain all day; the
`ci.yml` here is a distilled template (the original also had package-specific web-ui, voice and heavy
lanes), everything else is the real file with names swapped for placeholders.

## What each piece does

| File | What it does | pr-chain needs it |
|---|---|---|
| `.github/workflows/ci.yml` | Lint (narrow ruff set), compile check, sharded unit tests, merge-queue support | yes — list its check names, such as `ci/tests` and `ci/standards-check`, in pr-chain.toml `[accounts] checks` |
| `.github/workflows/pr-gates-dod.yml` + `scripts/pr_gates_dod.py` | Definition-of-done check run (`dod/ready-for-review`): PR body has `Fixes #N`, bug fixes have a Fix brief, features touch `docs/specs/`; posts exactly one check run, never comments; controlled by `.github/pr-gates.toml` | yes — draft PRs must pass this before the merge gate |
| `.github/workflows/auto-merge.yml` | A merge bot: merges a PR with `gh pr merge` at a pinned head once its gates hold. It is not GitHub's merge queue | optional — pr-chain's `--land` merges PRs itself |
| `.github/workflows/auto-merge-relay.yml` | Relay that re-runs CI on main after a merge by the bot (GITHUB_TOKEN pushes trigger nothing) | yes, if you use `auto-merge.yml` |
| `.github/workflows/ci-after-auto-merge.yml` | CI against main itself after each merge by the bot | recommended |
| `.github/workflows/pr-overlap.yml` + `.github/scripts/pr_overlap_detector.py` | Marks two open PRs that edit the same lines so the chain picks one | recommended |
| `.github/workflows/stale-pr-sweeper.yml` + `.github/scripts/stale_pr_sweeper.py` | Lists PRs with no activity for 5+ days and labels them `status/stale`; never comments on or closes a PR ([details](docs/stale-pr-sweeper.md)) | optional |
| `.github/scripts/setup-branch-protection.sh` | One command to configure branch protection, required checks, CODEOWNERS review; `--check` verifies | yes (run once) |
| `.github/CODEOWNERS` | Code-owner review; the two accounts in pr-chain.toml `[accounts]` own everything | yes |
| `scripts/changelog.py` + `changes/README.md` | The changelog-fragment rule: a PR adds `changes/<issue>.<section>.md`, never edits `CHANGELOG.md`; `check` enforces it in CI | yes — matches pr-chain.toml `[changelog]` |
| `.github/pull_request_template.md` | Pre-fills each PR body with the sections review and the DoD gate require | yes |
| `docs/specs/TEMPLATE.md`, `docs/specs/FIX_BRIEF.md` | Spec template and fix-brief format the DoD gate looks for | yes (DoD) |
| `../SOFTWARE_DEVELOPMENT_LIFECYCLE.md` | The whole human+agent development flow these gates enforce; adapt account names and worktree paths | read first |

## Order to adopt

Every PR body has `Fixes #N`, `## Fix brief` (`Root cause:` and `Regression test:`), and `## How to see it`. Copy the template in step 1 and fill in these sections before opening the PR.

1. Copy `.github/CODEOWNERS`, `.github/pull_request_template.md`, `scripts/changelog.py`, `changes/README.md`, `docs/specs/` and edit the placeholders.
2. Copy `ci.yml`, rename jobs to your check names, point the shards at your test layout.
3. Run `bash .github/scripts/setup-branch-protection.sh --check` (read-only), then without `--check` from an
   admin account to switch on branch protection and the required checks.
4. Copy `pr-gates-dod.yml` + `scripts/pr_gates_dod.py`, add `.github/pr-gates.toml` with
   `dod.enabled = true` (until then the job exits 0 and posts nothing).
5. Copy `auto-merge.yml`, `auto-merge-relay.yml` and `ci-after-auto-merge.yml` if you want the merge bot.
   Leave GitHub's merge queue disabled when using `pr-chain --land`: GitHub CLI can enqueue a PR instead of merging
   it, and pr-chain does not wait for a queued PR to merge.
6. Optional: `pr-overlap.yml`, `stale-pr-sweeper.yml`.

## Repo settings to switch on (Settings tab)

- Branches > Branch protection on `main`: require a pull request before merging, require review from
  code owners, require status checks (`ci/tests`, `ci/standards-check`, `dod/ready-for-review`),
  require branch up to date, block force pushes.
- The required check names must exactly match the ones in pr-chain.toml `[accounts] checks`.
- Actions > General > Workflow permissions: read-only; the merge workflows use a dedicated PAT or app
  only where they must write.
