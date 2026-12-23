# Agent safety controls

## Goal

Stop runaway agent subprocesses, optionally bound daily token use, check protected settings after every agent outcome, and prevent simultaneous claim recovery from racing.

## Behavior

- Agents run in a new process session. When the configured timeout expires, pr-chain sends TERM to the process group and escalates to KILL if it does not exit promptly. The default is 60 minutes; `-1` disables the timeout.
- `limits.daily_token_cap` is opt-in and defaults to `-1` (unlimited). Before each agent launch, pr-chain reads today's local-date agent token totals from `ledger.jsonl` while holding a shared lock. Reaching the cap refuses the launch. Missing, malformed, or uncountable usage fails closed with a visible error. The active agent can finish above the cap; subsequent launches are refused.
- The settings tripwire runs from `finally` around the agent process and result handling. Damage is recorded and writes STOP even when process startup or execution raises.
- Claim creation, stale-claim removal, and release take the same per-PR OS file lock. Only one process can recover and recreate a stale claim at a time.

## Configuration

The operator may override `agent_timeout_minutes` or `daily_token_cap` in `[limits]` in `pr-chain.toml`. The daily cap counts token fields parsed from supported agent result records and persisted on the agent ledger row. No external usage service is called.

## Validation

Stub-only tests exercise a timed-out process with a child, an exception through the tripwire, readable and unreadable usage, and simultaneous stale-claim recovery.
