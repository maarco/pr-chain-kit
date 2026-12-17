# Recover a stage agent after a controller crash

- Issue: #83
- Status: Implemented
- Owner: pr-chain maintainers

## Problem

A controller can die while its detached agent subprocess keeps running. The next controller then has no saved process identity and can start another agent in the same stage, wasting work and allowing concurrent writes.

## Goal and non-goals

When enabled, record enough local runner state to reconnect to a surviving stage agent or recreate an ended agent from the same runner command. Keep stage output and worktree changes outside the agent process. Default behavior remains unchanged.

This implementation covers the local subprocess runner. It does not add cloud/container creation or remote session APIs.

## What people see

Set `[agent] recover_runs = true` in `pr-chain.toml`. After a surviving agent releases its inherited stage lock, the restart logs that it reused the completed result. If the old process is unavailable, it logs that the stage environment was recreated from the recorded runner template. A `run.json` file beside stage output records the environment and session.

## Contract

- `[agent] recover_runs` is a boolean and defaults to `false`.
- `run.json` stores an environment identity, a digest of the runner command, checkout path and head, stage cwd, agent pid and process start marker, status, and update time. It does not store the command or environment values.
- A controller restart waits for the spawned agent's inherited stage lock before reading the recovery record. If the agent finishes successfully, its result is reused; no second process is started.
- An unavailable process is launched using the current command only when its digest matches the recorded template. The record marks that recreation.
- Stage worktrees and stage output stay below the configured persistent work and worktree locations.

## Scenarios

- If recovery is disabled, agent launch and output behavior remain unchanged.
- If the controller dies while its agent is alive, then restart waits for that agent and does not start another copy.
- If the recorded agent is no longer available, then restart launches one replacement from the same runner template and records that it was recreated.
- If the configured runner template changed, then recovery stops with a visible error instead of running a different template silently.
- If the stage completes normally, then its record is marked complete with the result code.

## Failure modes

- A malformed record is treated as missing and replaced with a fresh record.
- A reused pid does not count as the same process because the process start marker must match.
- A different host/container identity makes the prior process unavailable and triggers recreation.
- A changed runner template fails visibly rather than running a different environment.
- If no agent timeout is configured, recovery waits up to 60 seconds for the inherited stage lock, then reports a timeout.
- An attempt-scoped supervisor records the actual process exit status in `exit.json`; log result events are not treated as proof of success.
- A missing, malformed or mismatched exit record cannot prove success. An in-flight attempt without a verifiable exit record may be recreated only after its inherited lock is released.
- Legacy in-flight records have no attempt ID, so their exit cannot be verified and they may be recreated once their lock is released.

## Decisions

- The feature is opt-in to preserve current users' behavior (maintainer decision, issue requirement).
- Only a digest of the runner command is persisted so command arguments and credentials are not written to recovery metadata (maintainer decision).
- The existing persistent stage worktree is the recovery copy for uncommitted work; this issue does not add another source archive (maintainer decision).

## Test plan

`chain/tests/test_issue_83_recovery.py` kills the controller after the fake agent and recovery record are live, restarts it, and asserts that the same agent completes without a second launch and that environment/session metadata is present.

## Docs and changelog fragment

- `docs/OPERATOR.md` documents the opt-in setting and restart behavior.
- `changes/83.added.md` describes stage recovery.

## Open questions

Remote container lifecycle operations need a runner API and are outside this local subprocess implementation.
