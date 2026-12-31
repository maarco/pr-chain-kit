# Supervised PR agent controls

Issue: #72

A PR may be held by a per-PR command lock or by a claim owned by `auto` or `resume`. The board shows the lock state and offers controls only when a live, supervised agent registration belongs to that claim. The registration exposes a random run identity to the board, not the owner PID or systemd unit.

## Opt in

Set `[agent] supervised_controls = true` in `pr-chain.toml`. This is disabled by default and currently requires Linux, cgroup v2, and a working user systemd manager. Upgrade and restart **all** chain processes that share the work directory before enabling it: older versions do not understand the durable control hold and could reclaim a PR after its supervisor dies. Agents on unsupported hosts fail to start rather than silently falling back to an uncontained process.

Each opted-in PR agent runs in a uniquely named user systemd scope. Before launch, the runner writes a control hold under the existing per-PR claim lock. Once systemd reports the scope active, the runner records the unit and cgroup identity and publishes a per-run mailbox. A stale owner PID, a reused PID, an absent hold, a different run identity, or an out-of-tree mailbox is not a controllable registration. The PR directory and mailbox must resolve beneath the resolved `work/prs` directory, so a PR directory symlink cannot move mailbox state outside that tree.

## Actions

- **Stop Now** requires confirmation. The supervisor stops the owned scope, waits for its launcher, and checks that the cgroup is gone or reports `populated 0`. Detached children that remain in the scope are included. The control is reported complete only after that verification.
- **Save Work And Stop** asks the agent to acknowledge the request, preserve its work and write `control-handoff.md` in its stage directory. A nonempty regular handoff is required before the supervisor stops the scope. The stage worktree is retained even if its work was committed locally; the control does not push the work. When the agent ran in a stage Git worktree, the runner also records its final commit under `refs/pr-chain/agent-stops/<pr>/<run>` so it remains reachable if that clean worktree is later removed. Uncommitted changes remain in the retained worktree.
- **Custom Message** queues free text for the current agent. The agent acknowledges it separately and reports completion or failure. The board records the request and result without copying the message into the ledger.

The prompt asks the agent to poll its mailbox between steps. This is cooperative, not an interrupt or a guarantee of delivery: an agent can be busy, fail to poll, or exit. A board timeout means the outcome is unknown; it does not prove the request was not received. A stop can supersede a pending message or save request, whose outcome remains unknown. The board records `board` as the actor; it does not authenticate individual humans.

After a verified stop, the runner records `STOPPED`, releases the claim, and preserves the stage worktree and handoff. If startup, termination, or registration cleanup cannot be verified, the hold and claim remain. Once the supervisor exits, the board shows “Cleanup required” for that PR. Stale or exited runs reject new control requests. A hold is deliberately not removed by normal stale-claim cleanup.

## Recovery and limits

Inspect `<work>/claims/<pr>/control-hold.json` for the run's unit and, after registration, cgroup identity. Do not remove the hold merely because its owner PID has exited. Verify the named scope and all its processes have stopped, including detached descendants, before clearing a hold. If systemd is unavailable or the cgroup identity was never established, investigate the host state first; the chain cannot automatically prove cleanup in that case. A process deliberately moved into a different systemd unit is outside this scope's containment.

The scope launcher receives the user-systemd bus environment; the agent receives only its configured filtered environment, restored through an anonymous descriptor before execution. Read-only roles and restricted sandbox profiles retain their existing filesystem restrictions. An agent that cannot write a handoff must report failure; the board does not bypass the sandbox. The feature does not provide a portable control path on macOS.

## Verification

`test_control_full_flow.py` drives the board HTTP endpoint and real supervised runner with disposable fake agents. It covers message acknowledgement, save and handoff, stop confirmation, a nonresponsive agent, missing handoff, stale runs, and cross-origin rejection. `test_agent_scope.py` checks detached and SIGTERM-resistant children, startup timeout cleanup, and a child outliving its parent on hosts with user systemd. Mailbox, registry, claim-hold, and supervisor tests cover concurrent requests and unverified cleanup. `tests/issue-72-lock-actions.mjs` exercises the visible buttons with fake API data.
