# Shared coordination acceptance checklist

Run the graph validator for the structural checks. Use isolated repositories for races and fault injection, followed by a two-controller rehearsal against a disposable GitHub repository.

## Structural review

1. The versioned JSON manifest resolves every focused config file: workflow, settings, models, prompts, GitHub, approval, environments, and security; secrets are external references.
2. The source map accounts for TOML, flow/model/command/profile files, prompts, environment variables, CLI overrides, Python defaults, and dynamic behavior, with precedence and configurable-versus-contract fields explicit.
3. Trace both a picked issue and an existing PR from the declared start to the same fresh-claim step. Reject duplicate node names, a second acquisition, and transitions to missing nodes or end states.
4. Every intended node is reachable; every path ends or enters a documented wait/retry with an exit condition, and bounded loops have explicit limits.
5. Selection settings explicitly state whether eligible PRs run first or P0/P1 issues preempt lower-priority PRs, plus issue order (P0–P3), tie-breakers, and limits on concurrent and open PRs.
6. Issue eligibility explicitly lists accepted and blocked labels, assignment and existing-PR exclusions, issue exclusions, prior-failure cooldowns, and existing-branch reconciliation.
7. Before launching a builder, the build path checks the global stop control and `NO-BUILD`; its settings/contracts cover red-test-first, builder report, commits, clean tracked worktree, changed test file, disk space, ruff, changelog/fragment rules, and draft-PR creation.
8. Scout configuration sets when it may run, issue labels and required content, deduplication, and per-run and minimum-interval limits.
9. Every profile defines all nine roles—addendum, build, escalate, fix, gate, redesign, review, scout, and UI—and every role resolves to a declared model and command.
10. Agent-call budgets cover all nine roles including escalation, with the meaning of finite values and `-1` stated.
11. Prompt text is in separate files; every configured prompt, escalation-dispute prompt, shared field guide, and project field guide resolves under the documented override rules.
12. GitHub stage configuration maps review, fix, audit, UI review, human gate, and needs-person states to explicit labels and defined transition/cleanup behavior.
13. The graph and settings represent the full existing review-to-landing flow, including required CI, individual landing, batch-ready/resume behavior, and head-change routes.
14. Recovery settings separate the 15-minute heartbeat and three-missed-beat threshold from checkpoint cadence; versioned state records typed issue/PR identity, visible UTC-ms claim ID, unique generation/run ID, and checkpoint identity, while environment config records authenticated identity, last-seen/stale status, and a concurrent-update policy.

## Deterministic simulation

15. A selector fixture confirms the configured PR/issue rule (including the P0/P1-versus-lower-priority-PR case), P0–P3 ordering, tie-breaks, and the resulting build-versus-scout choice.
16. Intake fixtures prove accepted/blocked labels, assigned issues, existing PRs, exclusions, cooldowns, limits, and existing branches each produce the configured selection or skip result.
17. With `NO-BUILD` present, both the issue builder and scout stay idle, and eligible PR work continues; with the global stop active, no new workflow work starts. Clearing each control restores only its documented path.
18. Scout runs only under its configured no-work condition, respects its issue count and interval, and skips duplicate or incomplete candidate reports.
19. Two simulated workers claiming the same resource in the same UTC millisecond produce one winner with a distinct internal generation; the loser starts no work.
20. The winner waits ten seconds and verifies the uncached authoritative claim; a changed, hidden, or unreadable claim prevents work from starting.
21. Review fail, no-verdict, fetch failure, head drift, and retry-limit scenarios route to the configured fix, retry, or parked state and never bypass a required review.
22. Audit and UI fixtures cover pass, fail, no-verdict, fetch failure, changed-head, and retry-cap routes; UI failures reach the configured fixer, and stale head-bound verdicts are rerun.
23. The default gate waits for a human; when screenshot-agent approval is explicitly enabled, its configured model, uncertainty-to-human route, exact-head binding, and decision evidence are exercised.
24. Individual-PR CI fixtures prove pending checks release the work slot, green checks permit only the configured landing path, and red, timeout, or moved-head results take their named routes.
25. Batch fixtures prove only an approved audited head reaches `BATCH-READY`, the batch lander completes it, and a new head restarts the required checks.
26. Checkpoint fixtures capture committed, staged, unstaged, and allowlisted untracked work without changing the live index; excluded ignored, secret-like, cache, dependency, generated, binary/size, and symlink cases follow policy.
27. Failed or ambiguous checkpoint uploads stay unconfirmed until reconciled; restoration verifies the digest and exact remote object IDs before opening an isolated worktree.
28. Takeover cannot begin before an observer continuously sees no newer heartbeat for three 15-minute intervals; observer restart, API outage, or uncertain state cannot trigger takeover from absence or clock skew.
29. A live supervisor with a hung agent is distinguished from useful progress, and a disconnected or returning old worker suspends itself while its divergent local work remains separate from active work.
30. Resume restores the latest confirmed checkpoint and existing PR without duplication; with no checkpoint it records that fact and restarts safely from the configured base.

## Disposable GitHub and implementation verification

31. Competing environments create and replace claim refs with GitHub `updateRefs` expected-old values; one first claim wins, same-millisecond IDs remain distinguishable, and losing transactions change no refs.
32. A ten-second verification and every heartbeat/checkpoint update are fenced by the current generation; a stale generation is rejected, including after an A→B→A ownership sequence.
33. Issue-to-PR handoff survives crashes after branch push, PR creation, and metadata updates. Verify PR ownership before releasing the issue and check that a failed release preserves the pending handoff. Confirm multi-issue PRs are handled and linked, closed, or merged PRs are reconciled before replacement work.
34. The permission boundary proves workers and agent subprocesses cannot bypass the publisher to mutate claims, branches, labels, comments, PRs, approvals, or merges; only the authorized publisher can perform those writes.
35. A returning pre-takeover worker cannot publish any state-changing action; takeover and all pending side effects serialize against one current generation.
36. GitHub checkpoint promotion records the exact confirmed commit and operation ID; a new environment restores it, while public fields, refs, and artifacts exclude credentials and prohibited private data.
37. Lost replies, rate limits, outages, Actions queue limits, and partial issue/PR writes reconcile from durable operation IDs without duplicate PR/merge effects or overwriting human text and unrelated labels; unresolved outcomes remain automatically blocked and retryable.
38. At least two authenticated environments register and update last-seen/stale status concurrently without erasing policy or each other's records; stale reads are not treated as an empty registry, and repository-wide PR/open-PR limits hold across hosts.
39. The disposable repository confirms actual GitHub plan, GraphQL, ruleset, branch-protection, publisher, runner, and token permissions support the protocol, including absent-ref creation, atomic multi-ref updates, and denial of direct worker writes.
40. Cutover evidence shows issue building disabled on every old environment, active work and in-flight publishing drained, waiting PR/CI/human-gate work accounted for, old credentials unable to publish, and the fresh configuration starting without a settings migration.
