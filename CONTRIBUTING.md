# Contributing to pr-chain

Bug reports, fixes and new features are welcome. Open an issue first for anything bigger than a bug fix,
so the design can be agreed before you build it.

## Set up

```bash
git clone https://github.com/maarco/pr-chain-kit && cd pr-chain-kit
for t in chain/tests/test_*.py; do python3 -B "$t"; done     # Python 3.14+, git; ruff optional
python3 -m pytest -q $(python3 -B chain/check_test_discovery.py)   # the pytest-only modules; needs pytest
```

The tests use scratch git repos. A test may use real tools, real downloads or a real browser when that is what
proves the behavior; it never needs your GitHub login and never writes to GitHub. Run the chain itself from
the clone with `python3 -B bin/pr-chain ...` and a `pr-chain.local.toml` (gitignored) at the repo root.

## Where things live

| Change | Files |
|---|---|
| The chain's steps, routing and limits | `chain/flow.json`, `chain/chain_steps.py`, `chain/chain_engine.py` (see `chain/ENGINE.md`) |
| What agents are told | `chain/prompts/*.md` |
| Config keys | `chain/config.py` and the commented template `pr-chain.toml` |
| The board | `bin/pr-chain-board`, pages in `chain/board/` |
| The `pr-chain` command and `init` | `pr_chain_kit/cli.py` |
| CI for the repos the chain runs on | `starter-pack/` |

## Rules for a PR

- One change per PR, linked to its issue (`Fixes #N`).
- The PR body has these sections, or review fails it (the PR template already has the headings):
  - `Fixes #N`
  - `## Fix brief` with a `Root cause:` line (for a feature, what is missing) and a `Regression test:` line
  - `## How to see it` with the exact steps or command that shows the change
- New behavior gets a test in `chain/tests/` that fails without the change. Test against the real thing when you
  can (a real release archive, the board in a real browser) rather than a fake written from memory (#318, #323).
- User-visible changes add a note file `changes/<issue>.<added|changed|fixed>.md` (not needed for docs-only or
  test-only changes); the release folds them into `CHANGELOG.md`.
- A new setting goes in `chain/config.py` with a safe default, plus a commented line in `pr-chain.toml`.
- Nothing project-specific in the kit: names, paths and commands of one repo belong in `pr-chain.toml`
  or `examples/`.
- No real account names, hostnames, home paths or tokens anywhere, screenshots included.
- Board changes: attach a screenshot.

CI runs on Linux and macOS with Python 3.14 only. It runs the test scripts in parallel, one per core, then runs under
pytest the modules that `chain/check_test_discovery.py` lists; add a test file that only runs under pytest to that list.
CI also builds the package and smoke-tests the `pr-chain` command. In this repository, macOS tests for pushes to `main`
and for PRs from its own branches run on self-hosted runners; PRs from forks run on GitHub-hosted runners.
A maintainer reviews and merges.

## Releases (maintainers)

Versions follow Semantic Versioning. The version lives only in `pr_chain_kit/__init__.py`. Releases normally come out
nightly from `.github/workflows/nightly.yml`; see "Stable release updates" in `docs/OPERATOR.md`. To release by hand:

1. Set `__version__` in `pr_chain_kit/__init__.py`.
2. In `CHANGELOG.md`, rename `## [Unreleased]` to `## [X.Y.Z] - YYYY-MM-DD` and add a new empty `## [Unreleased]` above it.
3. Commit, then `git tag vX.Y.Z && git push origin main vX.Y.Z`.

The tag runs `.github/workflows/release.yml`: all tests, a check that the tag matches the version and the
changelog, build, a GitHub release with that changelog section as notes, and an upload to PyPI when the repository
variable `PYPI_PUBLISH` is `true`.

One-time setup, before the first release:

- PyPI: Account settings > Publishing > add a pending publisher: project `pr-chain`, owner `maarco`,
  repository `pr-chain-kit`, workflow `release.yml`, environment `pypi`. No PyPI token is stored anywhere.
- GitHub: Settings > Environments > new environment `pypi` (optionally require a reviewer, so every
  upload waits for a click).
- GitHub: Settings > Branches > protect `main`: require a pull request and the `ci` checks.
