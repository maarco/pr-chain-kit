# Board controls for locked pull requests

Issue: #72
Status: Implemented
Owner: pr-chain maintainers

## Problem
A running PR chain holds `locks/<pr>`, but the board did not expose that state or offer a way to stop or redirect its agent.

## Goal and non-goals
Show active PR locks and let the local board user stop a run, request a save-and-stop handoff, or queue a message. This slice does not add cloud calls, paid services, or controls for issue-building runs.

## What people see
On `/prs`, an active PR row shows “Locked · Actions”. Opening it exposes “Stop now”, “Save work and stop”, and “Custom message”. Stop asks for confirmation. Responses show delivered, stopped, or a failure reason.

## Contract
- `GET /api/prs` and `GET /api/pr/<n>` include `lock: {locked, agent_running}`.
- Same-origin JSON `POST /api/pr/<n>/lock` accepts `{action: "stop", confirmed: true}`, `{action: "save"}`, or `{action: "message", message: "…"}`.
- Each request is atomically queued as `locks/<n>/requests/<id>.json`; the running agent checks that directory and acknowledges handled requests in `acknowledgements/<id>.json`. `request.json` remains a snapshot of the latest request for inspection. The board reports delivery only after that request's acknowledgement arrives.
- Stop actions end the agent process group and chain owner, release `claims/<n>` and `locks/<n>`, set state to STOPPED, and append an actor/action row to `ledger.jsonl`.

## Scenarios
- If a PR has a live lock and a user opens its row, then the page offers all three actions.
- If the user confirms Stop now, then the chain stops and the PR can be claimed again.
- If a user sends free text while the agent remains active, then the request file carries the exact UTF-8 text and the board reports delivered only after acknowledgement.
- If the user requests save-and-stop and the agent acknowledges, then the run is stopped and recorded.
- If the owner or agent has exited, then the board reports the stale lock or timeout and does not claim delivery.

## Failure modes
- Dead lock owner: remove the stale lock and report unlocked.
- Dead agent under a live owner: reject delivery and explain that the agent exited.
- Message or save request without acknowledgement: return a timeout result and leave the run available for inspection.
- Invalid action or empty/oversized text: return a validation error.
- Missing Stop confirmation: reject without signaling or releasing anything.
- Malformed state JSON while stopping: still release the process lock and claim and record the stop.

## Decisions
- Requests use files because the agent CLI starts with closed stdin and the issue selected request-file delivery for this slice.
- The board records `board user` as the actor because this local board has no user authentication layer.
- Stop waits for process registration to finish, then sends SIGTERM and SIGKILL as needed to the agent process group and signals the chain owner so the run cannot continue after its lock is released.

## Test plan
- `chain/tests/test_issue_72_board_locks.py` covers dead locks, live status, acknowledged message delivery, exited agents, confirmation, stop cleanup, ledger recording, and save timeout.
- `chain/tests/test_issue_72_board_registration_lock.py` covers Stop waiting until the agent process group is registered.
- `chain/tests/test_issue_72_board_message_ack.py` covers custom-message timeout when the agent does not acknowledge it.
- Run the board-lock regression test and existing board-screen/server tests with fake GitHub data; no real model or cloud calls.
- The board's locked state is conditional on the per-PR lock; no live reply is needed to show the controls.

## Docs and changelog fragment
- `docs/OPERATOR.md`
- `changes/72.added.md`

## Open questions
None.
