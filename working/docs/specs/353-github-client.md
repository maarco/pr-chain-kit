# 353: One GitHub client for every pr-chain process

Issue: #353. Status: approved for build, 2026-12-09.

## Problem

A host running the loop for four repos with one GitHub user token spends that account's GraphQL budget every hour
(measured 2026-12-09 on v0.1.3: about 730 points in 6.5 minutes after a reset, a pace of about 6,700 an hour against
5,000). When the budget is gone every `gh pr list` fails, the auto slot crashes before printing a result, the loop
starts it again 10 to 20 seconds later, and the account stays limited. Chain stages end ERROR and the boards go stale.

Root causes, from the call inventory of main a57b86d9 (79 call sites in the chain, 22 in the board):

1. Polling is GraphQL (`gh pr list --json`, `gh issue list --json`, `gh pr view --json statusCheckRollup`). GraphQL has
   no conditional requests, so every poll costs points even when nothing changed.
2. Each process and each board reads on its own timer. #335 shares the two lists for 60 s within one repo; `wait_ci`
   (every 60 s), label checks, the doctor's PR list (every resume) and the boards are not shared.
3. Data that can never change for a head SHA (files, additions, deletions, finished run logs) is read again.
4. Nothing slows down when GitHub says stop. `GH_TRANSIENT` has no rate-limit text; `cmd_pick` runs outside the
   error handler, so a limited pick crashes with no RESULT line; the loop restarts a crashed slot on its next lap.

## What GitHub provides (checked live 2026-12-09)

- A REST GET with `If-None-Match: <etag>` answered `304 Not Modified` does not count against the primary limit.
  Three 304s of `repos/kollaborai/kollab/pulls?state=open&per_page=100` left the core budget unchanged.
- `gh api -i` prints the status line and headers before the body. `gh api` exits 1 on a 304.
- Every REST answer carries `X-RateLimit-Remaining`, `X-RateLimit-Reset` (epoch seconds) and `X-RateLimit-Resource`.
- `GET /rate_limit` does not count against any limit.
- A limited request is answered 403 or 429. Primary limit: remaining is 0, wait until reset. Secondary limit: wait
  `Retry-After` seconds when given, else at least 60 s, increasing if it repeats; requests sent while limited can
  extend the block. A GraphQL limit can be reported as exceeded while `/rate_limit` still shows budget left (seen
  2026-12-09), so a limit answer is trusted over `/rate_limit`.

## Design

### Module: `chain/github.py`

One module owns how the kit talks to GitHub. It uses `gh` as the transport (so authentication, enterprise hosts and
proxies stay gh's job) and adds caching, conditional requests, GraphQL serialization and rate-limit guards.

Every GitHub API request from the chain, board, `merge_flow`, `agent-kit/land/land_pr.py`, `land/fold.py` and janitor
goes through the central runner in `chain/github.py`. User commands use `github.run()`; account and budget probes use
the same instrumented spawn path. Separate `gh auth token` credential reads do not make API requests. API calls are
logged for one rolling hour with kind, caller function, caller identity and duration; command arguments are never
recorded. GraphQL requests for an account are serialized across kit processes on the host.

```
class GitHubError(RuntimeError)       # a failed call; .status, .stderr tail
class Limited(BaseException)          # GitHub said stop; .until (epoch), .resource, .kind ("primary"|"secondary")
                                      # BaseException, like SystemExit: the 66 `except Exception` and the
                                      # `except RuntimeError` handlers in the chain and board must not turn a limit
                                      # into "nothing found". Caught by name only at the CLI entry, the loop, each
                                      # board request and thread, and the top of each agent-kit child.

class Guard                           # shared primary budgets and caller-local secondary pause files
    check(resource)                   # raise Limited while that resource is blocked; never touches the network
    observe(resource, headers)        # record remaining/reset; count the request
    trip(resource, kind, until)       # start or extend a block; never shortens one
    state() -> dict                   # for status and doctor

def run(args, env=None, check=False)  # the only place a `gh` process starts

class Client(repo, cache_dir, env=None)
    get(path, max_age=15)             # conditional GET, shared on-disk cache; returns parsed JSON
    get_pages(path, max_pages)        # follows Link rel="next", each page conditional
    get_forever(path)                 # data that never changes (a SHA's files, a finished run): read once
    run(*args, check)                 # any other gh command (writes, gh run view): guarded, limit answers trip the guard

    prs(state="open", limit)    -> list[dict]   # the dict shape `gh pr list --json` gave, for the fields callers read
    pr(n)                       -> dict         # one PR, REST names mapped to the same shape
    checks(sha)                 -> list[dict]   # check runs + commit statuses in statusCheckRollup shape
    issues(state="open", limit) -> list[dict]
    pr_links()                  -> {n: {closingIssuesReferences, reviewDecision}}   # one GraphQL query, 10 min
    rate_limit()                -> dict         # GET /rate_limit, free; feeds the guard
```

### Conditional reads

- Each `get` stores `{etag, fetched, body}` in `WORK/gh-cache/<sha256(login)[:16]>/<key>.json` (the folder #335
  created, one subfolder per account, so one token never gets another token's answers) and sends `If-None-Match`
  next time. The stored body is projected first: each endpoint has a list of the keys callers read, and the writer
  refuses any body that still holds a `patch` key, a `diff --git` line or a hunk header. Diffs stay in memory, as the
  board keeps them today. 200: store and return. 304: return the stored body and refresh `fetched`.
- `max_age`: a stored answer younger than this is returned without any request, so a burst of processes sends one
  request. A per-key lock serializes misses (as in #335).
- A missing or corrupt cache file, or an ETag without a body, means a plain GET.
- `get_forever` stores without an ETag and never asks again. Used for a SHA's file list and, in PR 2, a finished
  run's scrubbed result (never its log).
- A list read up to a page cap that still has a next page raises `GitHubError`; it never returns a silently short
  list.
- One `scrub()` removes secret shapes from anything written to disk or put in an error message (`GitHubError.stderr`,
  ledger rows, findings): `ghp_ gho_ ghs_ ghu_ ghr_ github_pat_`, `AKIA`/`ASIA` keys and the value after
  `aws_secret`/`secret_access_key`, `sk-`, `xox`, `Bearer ...`, `scheme://user:pass@`, JWTs (`eyJ`), `npm_`,
  `glpat-`, PEM blocks, and `key|token|secret|password` assignments.
- Dry runs read through the cache but write nothing.

### Field mapping (REST to the shape callers use)

| Field | REST source |
|---|---|
| number, title, body, baseRefName, headRefName, headRefOid | `pulls` list: `number`, `title`, `body or ""`, `base.ref`, `head.ref`, `head.sha` |
| updatedAt, mergedAt, closedAt | `updated_at`, `merged_at`, `closed_at` |
| isDraft, author, labels | `draft`, `{login: user.login}`, `[{name}]` |
| isCrossRepository | `head.repo` missing, or `head.repo.full_name != base.repo.full_name` |
| files, additions, deletions, changedFiles | `pulls/{n}/files?per_page=100` (GitHub's limit is 3,000 files, 30 pages), read once per head SHA. Each file becomes `{path: filename, additions, deletions}` (callers read `path`); never `patch`. additions and deletions are the sums; changedFiles the count |
| mergeStateStatus | `pulls/{n}` `mergeable_state` upper-cased, read with `get(max_age=120)` so its ETag catches changes from reviews and required checks too; `unknown` is re-read after 30 s |
| state | `pulls/{n}`: `merged` gives MERGED, else `state` upper-cased |
| closingIssuesReferences, reviewDecision | REST has no equivalent, so they stay GraphQL: `pr_info` keeps both (read per chain stage), and the PR lists get them from `pr_links()`, one GraphQL query of `number,closingIssuesReferences,reviewDecision` for all open PRs at most every 10 minutes (a few points). While that query is blocked, the last good answer is used with its age; with none, `Limited` is raised, never an empty list |
| statusCheckRollup | `commits/{sha}/check-runs?per_page=100`, every page, and a short read when `total_count` is larger is an error, never a partial list: `name`, `status`, `conclusion`, `startedAt`. Plus `commits/{sha}/status?per_page=100`, every page, checked against `total_count`; its `statuses` array holds the newest status per context: `context`, `state`, `createdAt`. Values are upper-cased to the GraphQL names callers compare (`success` -> `SUCCESS`, `in_progress` -> `IN_PROGRESS`, `timed_out` -> `TIMED_OUT`); null stays null. Keys are camelCase because `kit.check_results` and `merge_flow` sort on them |
| issues | `issues?state=<state>&per_page=100`, pages up to the caller's limit, entries with `pull_request` dropped: `number`, `title`, `labels`, `assignees`, `state` |

GraphQL stays only where REST has no equivalent: `reviewDecision` and `closingIssuesReferences` in `pr_info` (read
when a chain stage runs, not on a timer), the 10-minute closing-references query, and the board's repo counts. All go
through the guard.

### Guard

- Limits belong to the GitHub account, per resource, so the guard is keyed the same way:
  `$XDG_STATE_HOME/pr-chain/gh-limit/<login>.<resource>.json` (default `~/.local/state/...`), shared by every repo and
  board on the host. The effective token is the command's `env` over `os.environ`, else `gh auth token`; it is held in
  memory only. Its login is read once with `gh api user` and remembered as `sha256(token)[:16] -> login`. No token is
  ever written or printed.
- Resources: `core` for `gh api <rest path>`; `graphql` for `gh api graphql` and the `gh pr|issue|repo list/view/status`
  query commands; other `gh` subcommands (writes, `gh run`) check both. A GraphQL block never stops a REST read.
- `run()` checks the guard before starting `gh`, so every existing call site is covered on the day this lands.
  Blocked with `check=False`: a `CompletedProcess` with return code 75 and stderr
  `GitHub rate limit: paused until <time>`, so the callers that branch on `.returncode` keep working and the limit
  detector recognizes it. `gh_json`, `die()` and `land()` test return code 75 first. Blocked with `check=True`: `Limited`.
- Files are written with `chain/atomic` (temp file, `os.replace`, 0600) under a lock; folders are 0700. A corrupt
  guard file blocks that resource for 60 s and is logged; it never blocks forever.
- Budget is known before it runs out: the loop reads `GET /rate_limit` (free) every 60 s for each account the chain
  uses and records both resources, so low water works for GraphQL too, whose `gh ... --json` calls print no headers.
- A limit answer (status 403 or 429 with a rate-limit message, or `gh` stderr naming `API rate limit`,
  `secondary rate limit` or `abuse`) trips the guard after one `GET /rate_limit` when the response has no headers:
  - primary (`X-RateLimit-Remaining: 0`, or `/rate_limit` shows the resource at 0): blocked account-wide until its reset;
  - secondary with `Retry-After`: only the caller that received it is blocked for the exact interval;
  - otherwise secondary: only that caller is blocked for 60 s, doubling on each repeat up to 15 minutes. A clean call
    by that caller resets the doubling.
- While blocked, that caller's requests raise `Limited` at once, without running `gh`; other loop identities can
  continue using the same account.
- Low water: under 10% of a resource left, optional reads (scout, issue builds, board refreshes past their cache)
  are skipped; PR lists, CI checks and landing continue.
- Counters per token per hour: requests, 304s, limit answers.

### Chain behavior on `Limited`

- `Limited` is never a PR failure. A chain stage that meets it stops, leaves the PR's state unchanged, and the run
  prints `RESULT: LIMITED until=<epoch>`.
- `gh_json` re-raises `Limited` before its transient retries, and a limit message is tested before `GH_TRANSIENT`
  (whose "try again" also matches GitHub's secondary-limit text). `die()` turns a limit message into `LIMITED` before
  its transient path, so a limit never counts toward `TRANSIENT_CAP` or `retry_cap`.
- Reads that feed a gate (`codeql_alerts`, `check_summary`, CI reads, `live_head`, `human_signal`) must not turn a
  limit into "nothing found": `Limited` passes through their `except Exception`, and the gate holds.
- Children (`land_pr.py`, `fold.py`, merge-flow steps) catch `Limited` at their top, print
  `RESULT: LIMITED until=<epoch>` and exit 75. `land()` returns LIMITED on exit 75 before its LAND-FAILED branch, so a
  limit during landing changes no PR state, ledger failure row or retry count.
- `pick`, `auto`, `resume` and `doctor` print the same RESULT line and exit 75 (`EX_TEMPFAIL`). `cmd_pick` moves
  inside the error handling so a limited pick cannot crash without a result.

### Loop behavior

- Before starting any slot the loop reads the guard files: while the chain's account is blocked for `graphql` (or
  `core`), it starts nothing and naps until the block ends (in 5 s steps, so STOP still works). A child that exits 75
  or prints `RESULT: LIMITED until=T` has written that block.
- Any slot that ends with no RESULT line twice in a row waits 30 s, then 60, 120... up to 10 minutes before it is
  started again. A clean result resets it.
- The IDLE log lines print the real seconds.
- `pr-chain status` lists, per slot, how many times in a row it ended with no RESULT line and its last error line, so a
  crash loop is visible.

### Visibility

`pr-chain status` and `pr-chain doctor` print, per token key (with the login, read once with `gh api user`): remaining
REST and GraphQL budget, any block and its end, and the last hour's requests, 304s and limit answers. The board shows
"GitHub paused until HH:MM" while blocked.

## Delivery

- PR 1: `chain/github.py` with its tests; every `gh` start moved onto `run()` (bin/pr-chain, board, merge_flow,
  agent-kit, janitor); `Limited` handling in the chain, the children and the loop; `/rate_limit` polling; the timed
  reads moved to the client: `list_prs`, `open_issues`, `ci_red`, `ci_pending`, `wait_ci`, `human_gate`,
  `human_signal`, `pr_updated`, `pr_state`, the doctor's PR list, and the board's three timed lists (open PRs every
  60 s, open issues every 90 s, the spend index every 600 s); status and doctor output; operator docs.
- PR 2: the board's per-PR and per-issue pages on the client, `merge_flow`'s reads, `build_issue`, `scout`,
  `record_fold_flakes`, the janitor's list, and finished-run results through `get_forever`: only failing test ids and
  the lines `CI_FAILURE_LINE_RE` matches, with token shapes (`ghp_`, `gho_`, `ghs_`, `ghu_`, `github_pat_`, `AKIA`,
  PEM blocks) redacted, never whole logs.

## Scenarios

| # | Situation | Behavior | Budget |
|---|---|---|---|
| 1 | Nothing changed for an hour | every poll is a 304 or served under `max_age` | 0 |
| 2 | A push to a PR | list ETag changes: 1 list read, 1 files read for the new SHA, 1 PR read | 3 |
| 3 | A label added (`human-approved`) | labels are in the list: seen on the next poll | 1 |
| 4 | `main` moves | the list does not change; merge state is re-read per PR when the base SHA differs | 1 per open PR the chain ranks |
| 5 | CI finishes on a head the chain waits on | check-runs ETag changes | 1 to 2 |
| 6 | Primary limit, by the chain or anyone using the same token | every process stops calling until reset; loop sleeps; no PR ends ERROR | 0 until reset |
| 7 | Secondary limit with Retry-After | blocked for that long | 0 |
| 8 | Secondary limit, no Retry-After | 60 s, 120, 240 ... 15 min | 0 |
| 9 | GraphQL says limited while `/rate_limit` shows budget | treated as secondary | 0 |
| 10 | gh signed out, network down, 5xx | not a limit: the existing transient retries | as today |
| 11 | Cache file corrupt, or ETag without body | plain GET | 1 |
| 12 | Two processes miss the same key | lock: one request, the other reads the result | 1 |
| 13 | More than 100 open PRs or 500 issues | each page is its own conditional read | changed pages |
| 14 | A fork PR whose fork was deleted | `head.repo` missing: cross-repository | - |
| 15 | A PR closes | leaves the open list; doctor prunes cache files not read for 30 days | - |
| 16 | Commands with different `GH_TOKEN`s (approver, merger) | separate guard files per account: one account's limit does not stop the other | - |
| 16b | One account reached through `GH_TOKEN` and through gh's active account | same login, same guard file | - |
| 16c | GraphQL limited, REST fine | REST reads continue; GraphQL reads wait | 0 GraphQL |
| 16d | Token B reads a path token A cached | B's own cache folder: B sends its own request, never gets A's body | 1 |
| 21 | GraphQL budget falls under 10% | `/rate_limit` polling sees it before any 403; optional reads stop | 0 |
| 22 | A limit hits while landing | the land child exits 75; PR state, failure rows and retry count unchanged | 0 |
| 17 | Dry run | reads through the cache, writes nothing | as today |
| 18 | Clock skew | GitHub's epoch reset is used as given; a reset in the past means not blocked | - |
| 19 | A cached 200 body older than a day with no newer request | `max_age` passed, so the next read is conditional | 0 or 1 |
| 20 | GitHub returns `mergeable_state: unknown` | not kept past 30 s; rank treats it as not DIRTY | 1 |

## Not in scope (ideas)

- Webhooks relayed to the host: near-instant updates and almost no polling; needs a public endpoint and a secret.
- A GitHub App for the chain's reads: its own budget, separate from the personal account.
- Mergeability from local `git merge-tree` instead of GitHub's `mergeable_state`.

## Proof

- Unit tests with a stub `gh`: 200 with an ETag then 304 (one request, cached body); 403 primary, 403 secondary with
  and without `Retry-After` (gh started once, later calls blocked without starting gh); GraphQL blocked while a REST
  read still runs; `check=False` returns 75; `Limited` passes through `gh_json`, `die()` and the gate reads; one login
  via inherited and explicit env gives one guard file.
- Mapping tests compare REST fixtures (live payloads captured once, scrubbed, committed) with the GraphQL shapes the
  chain reads: fork PR, 101 check runs, a running check with a null conclusion, red-then-green statuses, a
  sidebar-linked issue.
- Leak tests in a throwaway HOME: every file the client writes is 0600 and every folder 0700; a stub that prints a
  fake `ghp_` token and a PEM block leaves no match under the cache, guard, ledger or state folders; no cache entry
  has a `patch` key.
- A test fails on any `gh` started outside `chain/github.py`.
- The whole existing `chain/tests` suite passes.
- Loop test: with the guard blocked, the loop naps until the end and starts no child.
- Live: GitHub's own counters, `gh api rate_limit` (free) every 60 s for 2 hours before and after, for the chain's
  account, with the four loops and boards running as usual. Target, account-wide: never limited, and GraphQL use
  while idle under 100 points an hour. Per-repo request counts come from the client's counters. Real limits are not
  provoked on a working account: scenarios 6 to 9 and 21 to 22 are proven by stub only.
- Leak test plants one fake of each `scrub()` shape in stub CI output, stderr and a files `patch`, then greps the
  cache, guard, ledger, state and loop log folders: zero hits.
