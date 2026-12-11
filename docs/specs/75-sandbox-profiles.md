# Editable sandbox profiles

Issue: #75  
Status: Implemented  
Owner: pr-chain operators

## Problem
Organizations need different stage-agent boundaries for different repositories and work. The existing agent settings provide one environment allowlist, HOME mode, and reviewer-only write denial, with no named profile or per-stage choice.

## Goal and non-goals
Allow operators to define named profiles in `[agent.sandbox_profiles]` and select them by stage in `[agent.stage_profiles]`. This slice applies writable directories, network access, environment names, HOME mode, and read-only or read-write permission mode. Profiles use bubblewrap on Linux. Container orchestration, host execution selection, per-repository overrides, and a board display are out of scope.

## What people see
The stage's `agent` ledger record includes `sandbox_profile`, containing the selected profile name or `null` for legacy runs. An unknown profile, unsupported backend, unavailable bubblewrap, or missing writable directory stops the stage before the agent starts.

## Contract
Each `[agent.sandbox_profiles.<name>]` table accepts `writable` (absolute directory paths), `network` (boolean), `env_allowlist` (list of names, optional), `home` (`inherit` or `per-stage`), `permission_mode` (`read-only` or `read-write`), and `backend` (`auto` or `bwrap`). `auto` resolves to bubblewrap. The selected profile name is set at `[agent.stage_profiles]` by role. No selected profile retains current behavior. `read-only` mounts the filesystem read-only, with configured writable directories and stage output, HOME, and the stage temporary directory writable. Read-only reviewer source trees remain protected.

## Scenarios
- If a profile sets `network = false` and the stage starts under bubblewrap, then its network namespace is isolated.
- If a profile lists a writable directory, then that directory is mounted writable; other filesystem paths remain read-only in `read-only` mode.
- If a profile sets an environment allowlist, then the stage receives only those inherited names plus the existing configured agent environment and runner values.
- If a profile selects `home = "per-stage"`, then the stage receives a fresh HOME which is removed after the run.
- If no profile is selected, then existing settings continue to control the stage as before.
- If profile enforcement is unavailable or misconfigured, then the stage does not start.

## Failure modes
1. Unknown profile selection: configuration loading stops with the offending stage and name.
2. Invalid profile field or type: configuration loading stops with a field-specific message.
3. Bubblewrap missing or unsupported backend: the stage returns a sandbox error before invoking the agent.
4. A configured writable directory is missing or overlaps a reviewer's protected source: the stage stops before launch.
5. Network isolation requested: bubblewrap unshares the network namespace; if the backend cannot be selected, the stage stops.
6. Profile environment allowlist contains token-like values: the existing GitHub token value filter still removes them.

## Decisions
- Maintainer authorized implementation of this build slice in issue #75; Linux bubblewrap is the only supported profile backend in this slice.
- Profiles are opt-in so existing installations retain their current behavior.

## Test plan
`chain/tests/test_sandbox_profiles.py` checks profile selection, environment and HOME restrictions, generated bubblewrap access restrictions, and fail-closed unsupported backends without external services.

## Docs and changelog fragment
This file documents the profile contract. `changes/75.added.md` announces named profiles.

## Open questions
Container backends, per-repository selection, and board display remain for follow-up work.
