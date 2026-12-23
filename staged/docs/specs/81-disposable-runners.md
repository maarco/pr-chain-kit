# Disposable stage runners

Issue: #81
Status: Implemented
Owner: pr-chain maintainers

## Problem
Stage agents consume resources on the controller. The runner boundary should allow stages to use user-managed SSH
hosts or local containers, with a provider-neutral contract for disposable cloud VMs.

## Goal and non-goals
Provide opt-in local container and SSH execution, and a tested cloud VM lifecycle interface. Keep local process
execution as the default. This slice does not ship a provider SDK adapter or make real cloud calls.

## What people see
Users configure `[runner]` in `pr-chain.toml`. `type = "local"` runs as today; `container` runs in the configured
image; `ssh` distributes stages across the configured host pool and copies the worktree back.

## Contract
`chain/runners.py` provides `RunnerTemplate`, `SSHRunner`, `ContainerRunner`, `CloudProvider`, and
`ManagedCloudRunner`. Cloud providers implement tagged listing, creation, health checks, stage execution, and
permanent deletion. The manager applies maximum instance, lifetime, idle, and spend limits. Runner environments
exclude cloud-provider credentials and controller GitHub config paths. `chain/config.py` reads optional runner settings; `bin/pr-chain` selects only
local, container, or SSH execution. Cloud providers are injected by an embedding host until an adapter is added.

## Scenarios
- If no runner type is configured, then stage commands continue to run locally.
- If container mode is enabled, then the worktree is mounted into the configured image and changes are visible to
  the controller after completion.
- If SSH mode is enabled, then each stage uses an available host below its per-host cap and its worktree is copied
  back after execution.
- If a managed VM is healthy and more work arrives before its idle timeout, then it is reused.
- If a managed VM becomes unhealthy, exceeds its lifetime, or sits idle past the limit, then it is deleted.
- If spend or instance limits are exhausted, then no additional VM is created and the stage reports a runner error.
- If the controller restarts, then `cleanup_leftovers()` deletes instances with the configured ownership tags.

## Failure modes
- No SSH hosts or a nonpositive host cap: reject the runner configuration.
- Every SSH host is at capacity: reject the stage with a visible runner error.
- SSH copy or command fails: return the command result or raise a visible transport error; release the host slot.
- Container runtime exits or times out: preserve its exit status or timeout result.
- Provider creation fails: propagate the error without recording an instance.
- A provider reports an unhealthy instance: delete it before replacement.
- Spend, lifetime, or instance cap is reached: refuse new work instead of launching an unbounded VM.
- Remote environment contains known cloud credentials: strip them before stage execution.

## Decisions
- The maintainer authorized this implementation slice; its design note ships with the code.
- Keep the local process runner as the default to preserve existing users' behavior.
- Keep provider SDKs and real cloud calls out of scope; fake-provider tests prove the lifecycle API.
- Require delete-only teardown in the provider contract because stopped instances can still incur charges.

## Test plan
`chain/tests/test_runners.py` exercises SSH slot release, container template wiring, fake-provider credential
filtering, VM reuse, idle deletion, orphan cleanup, and spend-limit refusal. A fake provider is used; no account or
network access is needed.

## Docs and changelog fragment
`docs/RUNNERS.md`, the runner references in `README.md` and `pr-chain.toml`, and `changes/81.added.md`.

## Open questions
None.
