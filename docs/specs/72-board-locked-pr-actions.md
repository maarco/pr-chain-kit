# Lock visibility for pull requests

Issue: #72
Status: Lock visibility implemented; agent controls deferred
Owner: pr-chain maintainers

## Problem
A PR can be held by `locks/<pr>` or by `claims/<pr>` when an `auto` or `resume` command is working on it. The board did not expose that state.
The attempted controls relied on PID files and process-tree snapshots to terminate
an agent, and on agent cooperation to deliver request files. Neither mechanism
provides the resource ownership and delivery guarantees the controls require.

## Scope
The Pull Requests list shows “Locked” for a live lock owner. Its details show
“PR lock active”. No process IDs are exposed. This snapshot does not establish
that an agent is running or that a PID still identifies the original process.

Stop now, save-and-stop, and custom messages are cut from this PR. Portable
process-tree scans cannot prove that detached or reparented descendants are gone,
especially during startup and exit. A request file and an agent instruction cannot
guarantee delivery or completion. More signal handlers, scans, or acknowledgement
files would leave the same class of defect reachable.

## Contract
- `GET /api/prs` and `GET /api/pr/<n>` include `lock: {locked: boolean}`.
- A live PR lock or claim owner reports `locked: true`; missing, invalid, or dead owners report false.
- Permission denied when probing owner liveness conservatively reports true.
- Status reads never remove or rewrite a lock, claim, state, or ledger entry.
- `POST /api/pr/<n>/lock` is unavailable and returns 404, including requests from
  older browser tabs. It cannot signal processes, queue messages, or release claims.
- Agent startup and its prompt retain their pre-feature behavior. This PR adds no
  process registration, subreaper, request queue, or acknowledgement protocol.

## Failure behavior
The board does not clean up stale locks: their chain remains responsible for
ownership and cleanup. A dead owner does not prove that every descendant exited.
Repeated requests to removed controls fail explicitly and preserve any existing
request files; no request can be reported delivered or overwrite another request.

## Verification
`chain/tests/test_issue_72_board_read_only.py` exercises the real POST dispatcher
without starting the app. It covers SIGTERM resistance, incomplete PID/PGID
registration, unregistered children, detached descendants, children spawned on
SIGTERM, double forks, and exited agents with adopted descendants. Every removed
control must return 404 and preserve lock and claim contents. Consecutive message
and save requests must leave existing pending requests untouched. Stale status
reads must preserve the lock. The page must offer no agent controls.

`chain/tests/test_issue_72_board_locks.py` checks lock visibility, missing and
invalid owner data, conservative permission handling, and absence of process IDs
in the response. Tests restore environment changes and use scratch data only.

`tests/issue-72-lock-actions.mjs` uses fake API data to verify visible lock status,
absence of action buttons, and capture the board screenshot. It makes no real
agent or GitHub calls.

## Deferred work
A future control feature needs process containment owned by a supervisor and an
agent transport with explicit delivery and completion semantics. This PR makes
no promise to stop, save, message, or release a running chain.
