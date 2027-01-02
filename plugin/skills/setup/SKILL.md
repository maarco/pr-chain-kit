---
name: setup
description: Walk a person through setting up pr-chain on their repository, from install to a first dry run. Use when someone asks to set up, install, try or onboard pr-chain (pr-chain-kit) on a repo.
---

# Set up pr-chain on this repository

You are guiding a person who may never have used pr-chain. pr-chain takes a repository's pull requests through
review, fix, audit, CI and merge, with a fresh AI agent for each stage.

## How to run this

- One step at a time. Before each step say in one or two plain sentences what it does and why. After it, say what
  you saw. Do not paste long output.
- Detect first. Ask only what you cannot find out, one question at a time, with your recommendation first.
- Run the commands yourself. The person only does what needs them: logging in, creating accounts, approving.
- Never ask for a password or token, and never type or print one. Logins happen in their own terminal.
- Do not run `--land` or `pr-chain loop` until the user says so after the dry run. Those push, comment and merge.
- Do not edit or push the default branch. Repository files go on a branch, in a pull request.
- Keep the configuration out of the repository: it lives in the user's config folder.

## 1. Requirements

Work in the person's repository (`git rev-parse --show-toplevel`). Check each of these and fix only what is missing:

- Python 3.14+, `git`, `uv`, the GitHub CLI `gh`, and Claude Code or Codex.
- Linux only: bubblewrap (`bwrap`), for the reviewer sandbox.
- Two GitHub accounts logged in (`gh auth status`): the one that opens PRs and a second one that approves and
  merges. GitHub does not let an author approve their own PR. If there is only one, explain that and stop here
  until they have a second account with write access, logged in with `gh auth login`.

## 2. Install

```bash
uv tool install --upgrade git+https://github.com/maarco/pr-chain-kit
pr-chain init --detect
```

`--detect` prints JSON: repo, checkout, default branch, accounts, required checks, and the check names seen.
If `pr-chain init --help` has no `--detect`, the installed version is too old for this guide: say so and stop.

Confirm the detected repository is real and reachable with `gh repo view OWNER/NAME` before writing it into settings.

## 3. Choose

Show what was detected and ask, one at a time, only what is missing or a real choice:

1. **Approver account:** one of `other_accounts`.
2. **Required checks:** `checks` when the branch already requires some. Otherwise propose names from
   `seen_checks`. If the repository has no CI at all, step 5 adds it first; the chain waits on these checks.
3. **Landing:** `pr` (merge one at a time, the recommendation for a first setup) or `batch`.

If a check name contains a comma, pass the selected checks as a JSON array, for example
`--checks '["tests (runner, 3.14)"]'`. Plain comma-separated input splits that check into two.

Leave screenshot review off for now (`--ui off`): it needs a script that starts their app.

## 4. Write the configuration

```bash
pr-chain init --dry-run --yes --approver ACCOUNT --checks '["CHECK NAME"]' --landing pr --ui off
pr-chain init --yes --approver ACCOUNT --checks '["CHECK NAME"]' --landing pr --ui off
pr-chain validate-config CONFIG
```

`init` prints `wrote CONFIG`, where `CONFIG` is the full path of `config.json`. `settings.json` is in the same
folder. `init` lists both accounts under `accounts.authors` on purpose: each approves the other's pull requests.

Then read the repository (its README, contributing guide, manifests and CI workflows) and edit `settings.json`.
Use full paths.

- `paths.work` and `paths.worktree_root`: give this repository its own folders, such as
  `/home/them/.local/state/pr-chain/REPO/work` and `.../REPO/wt`. The shared default collides when a second
  repository uses pr-chain on the same machine. Create both folders with `mkdir -p`.
- `repo.rules_doc`: the file that states the repository's rules. The default is `CONTRIBUTING.md`; change it
  when that file does not exist.
- `repo.python`: the path of the interpreter that has the project's test dependencies. Empty means
  `<checkout>/.venv/bin/python`; when that file does not exist, give the path of the interpreter that does run
  the tests.
- `repo.src_globs`: folders put on `PYTHONPATH`, such as `["src"]`.
- `repo.run_prefix`: words put in front of each merge check, such as `["uv", "run", "--project", "{wt}", "--"]`
  (`{wt}` is the worktree). Leave it empty when the commands run as they are.
- `merge_checks`: add it when the project is not plain Python, or its tests need options:

  ```json
  "merge_checks": [{"name": "tests", "match": ["*.py"], "cmd": ["python3", "-m", "pytest", "tests"], "timeout": 900}]
  ```

- `prompts/project-field-guide.md`: write a short guide there (where things live, how to test, what agents must
  not touch). The generated `prompts.json` already points `project_field_guide` at this file, and each stage reads it.

Run every test command you wrote once. The chain puts `repo.src_globs` on `PYTHONPATH`, so test with it set the
same way (`PYTHONPATH=src ...`). The project's own documented command may fail without it: fix the command or the
settings and run it again. If the tests themselves are broken, say so. Then validate the configuration again. If a configuration already exists,
do not overwrite it: show it and ask what to change.

## 5. Repository files

If any of these is missing, add it on a new branch and open one pull request for the person to merge:

- CI that runs the tests on pull requests and reports the required check names. A job that only checks out the
  code proves nothing: make it run the tests.
- `.github/pull_request_template.md`. Review fails a PR body without these sections, so use this text:

Do this before opening the PR. Search `gh issue list --state open` for an issue that tracks this setup work. Put
its real number in the `Fixes #N` line. Never open the pull request with `Fixes #` blank or `N` as a placeholder.
If there is no related open issue, ask the person to choose an issue or authorize creating one before opening the pull request.

  ```markdown
  Fixes #N

  ## Fix brief
  <!-- Write two lines below this comment:
  Root cause: where the wrong behavior is produced and why (for a new feature, what is missing)
  Regression test: the test file and what it asserts
  -->

  ## How to see it
  <!-- The exact steps or command that shows the change. -->
  ```

Open the pull request from the author account (`gh auth status` shows the active one), with a body in that shape.
Check that the branch name is unused first. If pushing or opening it is refused, give the person these two
commands with the real names filled in, and the PR body as a file, and carry on:

```text
git push -u origin BRANCH
gh pr create --base DEFAULT_BRANCH --head BRANCH --title TITLE --body-file BODY_FILE
```

 Show the
starter pack's review gates and branch protection (`pr-chain path` shows where `starter-pack/` is) as options; do
not change GitHub settings without being asked.

## 6. Verify

Block issue building and scouting for the first run, so the chain only works on pull requests. With `WORK` as the
`paths.work` folder you set, written out in full:

```bash
mkdir -p WORK
touch WORK/NO-BUILD
pr-chain permissions
pr-chain pick
```

`permissions` naming a missing permission is a failure to fix. `cannot verify` means it could not tell: say which
item, and carry on. If `pick` stops with a GitHub error, check the repository name and `gh auth status`, show the
last line of the error, and do not go further until it runs.

With an open pull request from a configured author (the setup pull request counts once it is open):

```bash
pr-chain run NUMBER --dry-run
```

With no open pull request, say the dry run waits for the first one. A dry run does not exercise the agents, CI or
merging. Say that plainly.

## Go live

Stop and give a short summary: what was configured, what is still unproven, and the next command. Only after a
clear yes, run one real PR and watch it:

```bash
pr-chain run NUMBER --land
```

It can push commits, comment, approve and merge. When that went well, offer the loop (`nohup pr-chain loop &`)
and the board (`pr-chain board`, http://127.0.0.1:8790). Tell them: with no NO-BUILD file, an idle loop builds
open issues into draft PRs and files new issues. Remove the NO-BUILD file only if they
want that.
