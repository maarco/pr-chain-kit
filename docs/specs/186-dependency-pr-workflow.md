# Dependency-bot PR workflow and unfixable metadata fast-stop (#186)

## Problem

Automated dependency-update PRs (Dependabot, Renovate) carry no linked GitHub issue or `## Fix brief`. When a repository enables the `dod/ready-for-review` `linked_issue` gate and authorizes dependency bots under `[accounts].authors`, `pr-chain` routed the missing linked issue to a credential-less fixer. Because fixers cannot create GitHub issues, they either fabricated self-referencing `Refs #<pr>` links (failing audit) or returned `BLOCKED` repeatedly until the chain rested six times, launched a redesign agent, marked the PR `STUCK`, and opened a `"Design needed"` bug issue.

## Configuration

`[dependencies]` in `pr-chain.toml` configures the dependency-PR lane (authorization still requires the bot account to appear in `[accounts].authors`):

- `authors`: bot logins classified as dependency-update PRs (default `["dependabot[bot]", "app/dependabot", "renovate[bot]", "app/renovate"]`). Matching normalizes GitHub GraphQL (`app/<name>`) and REST (`<name>[bot]`) spellings case-insensitively.
- `land_policy`:
  - `"major_human"` (default): auto-land minor, patch, and digest bumps after review and audit pass; park major or unclassifiable bumps at `AWAIT-HUMAN`.
  - `"auto"`: auto-land all bumps unless `human_paths_regex` matches.
  - `"always_human"`: park every dependency PR at `AWAIT-HUMAN`.
- Under `"major_human"`, semver-equivalent updates (such as `1.2.3` to `1.2.3` or `1.2` to `1.2.0`) are unclassifiable and held for human approval.
- `human_paths_regex`: optional regex over changed paths (such as `.github/workflows/`, `Cargo.toml`, or `Dockerfile`) that always require human approval on dependency PRs.

`[pr_gates.dod]` in `.github/pr-gates.toml` (`starter-pack/scripts/pr_gates_dod.py`) adds two fail-closed opt-in lists:

- `linked_issue_exempt_authors`: normalized bot logins exempt from `linked_issue` (default empty).
- `linked_issue_exempt_batch_authors`: merger logins whose non-fork `merge-flow/` batch PRs carrying a valid `<!-- merge-flow {...} -->` payload are exempt from `linked_issue` (default empty).

For all non-exempt PRs, `linked_issue` rejects self-referencing links pointing solely at the PR's own number.

## Chain and board behavior

1. **Dependency review and fixer briefs**: dependency PRs receive a `Dependency-update PR workflow` brief section instructing reviewers and fixers not to fail on missing linked issues or Fix briefs, never to fabricate self-referencing `Refs #<pr>` links, and to focus on lockfile/hash-install integrity, caller API compatibility, and tests.
2. **Dependency human gate (`AWAIT-HUMAN`, `gate_kind = "dependency"`)**: when a dependency PR requires human approval after review and audit pass, `pr-chain` posts a human-gate comment summarizing the updated packages and review/audit findings and pauses in `AWAIT-HUMAN` without requiring PNG screenshots. Adding `human-approved` (on GitHub or via the board's **Approve Update** button) lands it on the next `resume`; commenting sends feedback to a fixer.
3. **Unfixable metadata fast-stop (`NEEDS-PERSON`)**:
   - When `dod/ready-for-review` (in `ci_red` alone or in `merge_gates`) fails on `linked_issue` and no separate linked issue exists on GitHub, the chain stops immediately at `NEEDS-PERSON` with zero fixer calls.
   - When a fixer returns `BLOCKED` on findings that target only PR metadata (`pr.md`, `PR body`, `gates`), the chain stops immediately at `NEEDS-PERSON`.
   - When `rest_stop` is reached and finding history is exclusively PR metadata, the chain routes to `NEEDS-PERSON` instead of launching `redesign` or filing a `"Design needed"` bug issue.

## Validation

`chain/tests/test_dependency_workflow.py` verifies semver/grouped/digest/unknown/path classification, config validation, both `py` and `flow` engine routing (minor/patch auto-land, major human gate, unfixable `linked_issue` in `merge_gates` and `ci_red`, metadata-only `BLOCKED`, metadata-only `rest_stop`), dependency human-gate comments, board approval without screenshots, and `starter-pack/scripts/pr_gates_dod.py` exemptions and self-reference rejection.
