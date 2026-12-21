# Shared organization Git access and permissions doctor

Issue: #85  
Status: Implemented  
Owner: pr-chain maintainers

## Problem
An organization can host pr-chain on shared infrastructure, but operators need a least-privilege GitHub credential setup and a way to catch missing or excessive grants before a chain run.

## Goal and non-goals
Check the configured GitHub credential for the configured repository, report missing and excessive inspectable permissions, and document App setup, expiry, and rotation. This slice does not create cloud resources, manage secret stores, define operator roles, or write an action audit log.

## What people see
`pr-chain permissions` prints the configured repository, detected credential type, and each missing, excessive, or unverifiable permission. It exits zero only when the grants it can inspect match the required set.

## Contract
The command uses the existing `[repo].slug` and `[tools].gh` settings. `gh` reads its credential from its credential store or `GH_TOKEN` / `GITHUB_TOKEN`; App inspection uses `PR_CHAIN_GITHUB_APP_ID` and `PR_CHAIN_GITHUB_APP_PRIVATE_KEY` to sign a short-lived JWT in memory. The doctor does not read, print, persist, or pass token values in arguments. GitHub App installation grants and classic OAuth scopes are inspected from response metadata. Fine-grained token grants are not enumerable from the user response and are reported as unverifiable. Required App permissions are contents:write, pull_requests:write, issues:write, checks:read, and implicit metadata:read. Classic token scopes are repo and workflow.

## Scenarios
- If an App grant is below a required level, then the doctor names that permission as missing.
- If an App installation has an unrelated or higher-level grant, then the doctor names it as excessive.
- If a classic token lacks repo or workflow, then the doctor names the missing scope.
- If a classic token has an additional scope, then the doctor names it as excessive.
- If GitHub does not expose fine-grained grants, then the doctor says they cannot be verified and exits nonzero.
- If a credential request fails, then the doctor prints a generic inspection error without printing subprocess output.

## Failure modes
1. No configured repository: show a setup error before making a GitHub request.
2. `gh` missing or unauthenticated: report that permissions could not be inspected without showing stderr.
3. Repository installation endpoint unavailable: try classic-scope inspection, then clearly report unknown grants if unavailable.
4. Fine-grained token reports no OAuth scopes: report unverifiable rather than treating the token as permissionless.
5. App grant omitted: list the minimum required level as missing.
6. App has unrelated elevated grants: list each as excessive.
7. Secret text appears in command stderr: discard it and never include it in output.

## Decisions
- Use the configured `gh` executable and its credential store/environment because the kit already routes GitHub operations through `gh`; this avoids introducing a second token configuration surface.
- Prefer GitHub App installation credentials because their installation permission map is inspectable and can be limited to selected repositories.
- Report fine-grained token permissions as unverifiable when GitHub does not expose them; do not claim a successful audit based on absent scope headers.
- Keep roles and audit events out of this slice, as the issue explicitly defers them.

## Test plan
Red-first standalone tests `chain/tests/test_permissions_doctor.py` and `chain/tests/test_permissions_app_jwt.py`: fake GitHub CLI responses and signer cover missing and excessive App grants, classic scopes, App JWT claims, successful App checks, and token secrecy. Run with the repository's standalone test convention; no network or real credentials.

## Docs and changelog fragment
Update `docs/OPERATOR.md`; add this spec and `changes/85.added.md`.

## Open questions
None.
