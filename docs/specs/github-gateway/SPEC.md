# One GitHub gateway: every call measured, paced and never lost

Status, 2026-12-23: steps 1 to 4 are built, the rest is planned. Builds on `docs/specs/353-github-client.md` (the guard) and answers #353 and #729.

## The cause

One read is sent again for every old failed issue on every pass of a loop.

`issue_retry_evidence()` (`bin/pr-chain`, the `--json updatedAt` read) asks GitHub when an issue last changed. It does so
for each issue whose build ended "cannot reproduce" before fingerprints were saved. The open-issue list that the same
pass read a moment earlier already holds that date, but `_eligible_issues()` (`chain/shared_steps.py`) does not hand it
over. The caller that did hand it over was removed with the old local mode.

| Measured on the chain host, 2026-12-23 | Number |
|---|---|
| Old failures that cost one GraphQL read each, per pass | 131 in project A, 14 in project B |
| Calls of one account in the hour 10:00 to 11:00 | 7,154 REST + 7,877 GraphQL = 15,031 |
| Of the GraphQL calls, `issue view` | 6,232 (79%) |
| A 30 s sample: GraphQL calls a minute | 228, of which 214 (94%) are this one read |
| The same sample: GraphQL commands running, seconds per minute | 135 (GitHub allows 60 s of CPU time) |
| The same sample: all commands running, seconds per minute | 223 (GitHub allows 90 s of CPU time) |
| Commands at once | median 4, most 8 (GitHub allows 100) |

Why it reaches a limit: 7,877 GraphQL calls in an hour are more than the 5,000 points GitHub gives an account. The one
refusal whose text was kept says "API rate limit already exceeded", which is the text of that hourly quota. The logs fit:
about 930 lines name GraphQL and about 70 name REST.

CPU time is not the cause. The run time of a `gh` command is mostly its start and the connection: `gh api rate_limit`,
which costs GitHub nothing, runs 0.9 to 1.4 s on the chain host, as long as most other calls. And in the hour with 7,877
GraphQL calls GitHub refused none, although the commands ran about 78 s a minute, over the 60 s that are allowed.

Not proven:
- That every refusal came from the hourly quota. GitHub does not always say which limit it applied.
- Why `/rate_limit` showed about 2,000 GraphQL points used while the guard counted more calls than that. So the line
  counts these points itself and does not rely on that number.
- The number of calls in one pull request run. The report of about 20 labels and comments per restart was not re-counted.

Why the guard did not prevent it: it only reacts. It starts after a refusal, does not slow anything down, and turns a
refusal into a failed step for the caller. The branch `feat/gh-poll-redesign` is that guard: it was merged whole on
2026-12-09 and has nothing left to add.

## What GitHub allows

| Limit | Number | Source |
|---|---|---|
| Requests at once, REST and GraphQL together | 100 | [REST limits][rest] |
| REST points a minute (read 1, write 5) | 900 | [REST limits][rest] |
| GraphQL points a minute (query 1, mutation 5) | 2,000 | [GraphQL limits][gql] |
| CPU time per 60 s | 90 s, of which GraphQL 60 s | [REST limits][rest] |
| Requests that create content (comments, issues, pull requests, reviews, merges; not labels or edits) | 80 a minute, 500 an hour | [REST limits][rest], marked `triggersNotification` in the [API description][desc] |
| Primary, a user | 5,000 REST requests and 5,000 GraphQL points an hour | both pages |
| Primary, a GitHub App installation | from 5,000, at most 12,500 REST requests an hour | [REST limits][rest] |
| Primary, a workflow's `GITHUB_TOKEN` | 1,000 requests an hour per repository | [REST limits][rest] |
| Git | 15 reads a second and 6 pushes a minute per repository (recommended) | [repository limits][repo] |

GitHub also asks callers to send requests one after another, to leave a second between writes, to use conditional reads (a
304 costs nothing) and to prefer webhooks over polling ([best practices][best]). After a refusal: wait `retry-after`, else
until the reset, else at least a minute and longer each time. The limits can change without notice, so each is a setting.

[rest]: https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api
[gql]: https://docs.github.com/en/graphql/overview/rate-limits-and-query-limits-for-the-graphql-api
[desc]: https://github.com/github/rest-api-description
[best]: https://docs.github.com/en/rest/using-the-rest-api/best-practices-for-using-the-rest-api
[repo]: https://docs.github.com/en/repositories/creating-and-managing-repositories/repository-limits

## Ready-made parts

GitHub has no official Python SDK; its official ones are JavaScript, Ruby, .NET and Terraform.

| Package | Last release | License | Limits |
|---|---|---|---|
| **githubkit 0.18.0** | 2026-12-13 | MIT | Sync and async, REST and GraphQL, ETag cache, retry after a limit, and a throttler class made to be replaced |
| PyGithub 2.11.0 | 2026-12-04 | LGPL | Sync only. Waits between requests and writes, but inside one process |
| ghapi 2.1.12 | 2026-12-23 | Apache-2.0 | Pacing not checked |
| gidgethub 6.0.1 | 2026-11-20 | Apache-2.0, MIT | Async, low level. Pacing not checked |
| **mcp 2.4.1** (official MCP SDK) | 2026-12-23 | MIT | Lists Python 3.14 |
| GitHub's own MCP server | not checked | MIT, Go | Documents no pacing. Can point at a loopback address |

Nothing ready-made paces one account across processes. The proxies found cache answers or spread calls over several
tokens. So the line itself is our code; the client and the MCP server are not.

Decision: the official MCP SDK, in an environment of its own. The kit's updater unpacks an archive and never runs pip, so a
dependency in `pyproject.toml` would be missing on the chain host.

githubkit was planned as the service's client and is not used (decided in step 4). `github.run()` and `Client` already cover
all the service needs: the turn in the line, the pause and the second try after a refusal, the shared ETag cache, and the
name of the caller. githubkit would be a second path to GitHub with its own idea of a limit, and the service would depend on
packages. Without it the service runs on the kit's own Python, and only the MCP server needs the environment.

## Design

**The line.** One small SQLite file per account and host, next to the guard's files. A call asks for a turn, gets it when
every limit has room, and reports how long it ran. The line holds the budget, the queue and the counters. Because they
are on disk and not in a service's memory, a crash loses nothing and there is no service to go around.

**The ways in.** All take their turn from the same line:

1. `github.run()` for the kit's own code (step 1);
2. a `gh` stand-in, first on PATH, for people, scripts, scheduled jobs and skills (step 3);
3. the gateway service on a Unix socket, for callers that must not hold a token: the MCP server for agents (step 4).

**The service and the MCP server** (step 4) are two programs. The service (`chain/gateway.py`) holds the token, knows the list
of allowed calls and checks everything. The MCP server (`chain/gateway_mcp.py`) is started by the agent, has no token and
decides nothing, because an agent can also talk to the socket itself. The service tells `github.run()` for whom it calls, so
the line and `pr-chain status` count the call under that agent.

Rejected:
- *A service that holds queue and budget in memory.* When it is down, every call stops or goes around it.
- *Pacing inside each process with a package's own throttle.* Four loops start a new process every few seconds; none
  knows of the others.

**Two computers, one account.** Each host uses a fixed share of every per-minute and per-hour limit
(`gh_host_share`, stock 0.45, so two hosts stay under 90%). For REST the line also reads what GitHub reports as left for
the whole account. Give the chain host 0.7 and the other 0.2.

**Run time.** GitHub limits the time it works, and suggests to estimate it from response time. `gh` shows only how long the
whole program ran. Once a minute each loop makes a call that costs GitHub nothing; how long that takes is the start, and the
line takes it off the run time of every other call.

**Order.** Landing and people first, then the chain's work, then background reads. Background may fill 60% of the host's
share and normal work 85%, so a landing always finds room.

**When GitHub still says stop.** The guard notes the block. Every caller stays in line until it ends and then goes on, at
the paced rate. A refused call is sent again, because GitHub did not carry it out. If a command had already printed the
address of what it made, it is not sent again. After `gh_wait_max_seconds` the caller gets today's `LIMITED` answer.

**Failures.**

| Event | What happens |
|---|---|
| The files of the line or the guard cannot be read or written | A call of the kit fails at once with a clear error. It never goes out uncounted |
| A comment was not sent for that reason | Nothing stays pending, so nobody looks for it on GitHub and the pull request is not held up |
| Several programs start where there is no line yet, or one is killed while it makes the file | One makes it, the others wait `gh_lock_seconds` at most. A file that was left half made is finished |
| A call was sent, and its end or its count cannot be saved | The caller gets GitHub's answer. The failure is printed. The slot is free again when the longest run time of the call is over |
| GitHub refuses a call, and the pause cannot be saved | The call fails with a clear error, unless the command already printed what it made; then the caller gets that |
| Another process holds a file of the line, the guard or the cache and hangs | Callers wait `gh_lock_seconds`, then fail with a clear error |
| Many processes want the same read | One sends it. The others wait `gh_same_read_wait_seconds`, then get in line themselves; at their turn they take the answer if it is there |
| The computer's clock ran ahead and is set back | Records from the future count as made now |
| A process dies while in line | Its place is dropped after `gh_line_stale_seconds` |
| A process dies during a call | The call is closed and still counted |
| Restart of host or loop | The file is still there, and so are the counts |
| A call waits longer than a claim lives (45 minutes) | The claim is renewed through git in its own thread, which does not wait in line. The note that thread posts gives up after `gh_heartbeat_wait_max_seconds` |
| A typed `gh` gets no turn: the kit is broken or gone, the line cannot be opened, or the wait is too long | The real `gh` starts all the same and says that the call is not counted |
| The service is down (step 4) | Agents get an error that says so. The kit's own calls go on through the line |
| An agent gives up while its call is in line | A comment or label is not sent when its turn comes |
| A write went out and its answer is lost | The agent is told that it may have been carried out, and to look before it sends it again |
| The packages of the MCP server are missing or do not install | `install` says why and leaves nothing half made. The kit never imports them |

**Security.** The socket is local and readable by its owner only. The token stays in the service; an agent gets answers,
never the token. Through it an agent cannot merge, approve, close, delete, change settings, secrets, workflows or
releases, or reach a repository that is not configured. The list of calls is default deny. Its writes are limited to comments
and labels, and to its own pull request when its MCP configuration names one (`--only`).

- A label can start a merge or a deployment, so the allowed labels are a list too: the ones that hold work back, and what the
  settings add. The label for a person's approval can never be on it.
- A comment goes out under the operator's account. It carries the mark of an agent's note, so the chain never takes it for a
  person's word, and it cannot hold the chain's own marks.
- What an agent sends reaches `gh` on its standard input, or as a number and a configured name in a path. It can never become
  a flag, a path or the name of a file.
- Limit: an agent's name and `--only` come from its configuration, which it may be able to change. An agent that runs as the
  operator without a sandbox can also read the operator's own `gh` login. The gateway is the only way in for an agent that has
  no token, not a wall around one that has.

## Who calls GitHub, and how each gets behind the gateway

| Caller | Today | Moved by |
|---|---|---|
| Chain, loops, boards, land, fold, merge flow, janitor | `github.run()`: guarded, not paced | Step 1 |
| Git: `ls-remote`, `fetch`, `push` for claims, branches and batches | Direct. One `ls-remote` per old failure per pass | Step 2 |
| Updater (`pr_chain_kit/updates.py`) | Web request without a token: its own limit, 60 an hour per address | Step 3 |
| Agents the kit starts | No token and an empty `gh` folder, so no calls | Step 4 gives them the MCP server |
| Agents and people working on the kit or on a pull request | Hand-typed `gh` | Steps 3 and 4 |
| Scheduled agent tasks (4; 3 name `gh`) | Hand-typed `gh`; they check the quota first | Step 3 |
| Second computer: hourly triage, two screenshot jobs, board (not loaded) | Direct `gh` in the owner's private tools | Step 3 |
| Second computer: loop watch, board forwarding | No `gh` found. The watch reaches the chain host over SSH | Nothing |
| Private tools, about 25 scripts (cloud, hub, land, review, triage, watch) | Direct `gh` | Step 3 |
| Chain host: 4 loops, 5 boards and their hub | `github.run()` | Step 1 |
| Chain host: board watchdog, loop monitor (timers) | Not read | Checked in step 3 |
| Skills | No `gh` found | Nothing |
| Kit CI and releases | `github.token`, only to publish a release: its own limit, so it does not matter | Nothing |
| Starter kit merge workflow | A person's token (`PR_GATES_MERGE_TOKEN`), on GitHub's machines | Step 6: an app token |

**Finding a caller that goes around.** An answer to `gh api -i` shows how many REST requests GitHub has counted for the account
in the present hour. The line keeps that number with the call. `pr-chain status` takes the first and the last one of the hour and
subtracts the calls the line had out in between; 304 answers are free. What is left went around the line. No request is made for
it, no process is scanned and there is no alarm level.

- A typed `gh` that got no turn is named, when the line could note it. Everything else is "unknown".
- A call that sends several requests (`--paginate`, `gh run watch`) is one call in the line, so the rest shows as a gap. So
  does another computer on the same account.
- Calls that overlap the first look count as the line's, so the gap can be too small.
- GraphQL is not compared: `gh` shows no counter for it.

The existing test already fails on any new `gh` start outside `chain/github.py`.

## Fewer calls

| | Before | After | Step |
|---|---|---|---|
| The `updatedAt` read | 214 a minute | 0 | 1 |
| GraphQL, 30 s sample | 228 a minute, 135 s running | about 14 a minute, about 30 s running | 1 |
| A pass that finds nothing | at least 3 list reads | 0 when any process of the host read them within a minute | 2 |
| Project C: 4,066 passes in 24 h, 4,060 found nothing | about 12,200 reads a day | at most 4,320, mostly free 304s | 2 |
| `ls-remote` for the base branch | 1 per old failure, 131 per pass in project A | 1 per pass | 2 |
| `issue view` for the text of a failed build | 1 per failed build that kept its text, on every pass | 0; 1 after the issue was updated | 2 |
| `ls-remote` for claims while a pass looks for work | 1 per candidate | 1 per look | 2 |
| Requests of one state change | 6 | 4 | 2 |
| New comments of one run | 1 per event | 1, and 1 more when a person is needed | 2 |

"After" is worked out from the sample and the code. Each step measures it again on the chain host.

**Step 1 can ship alone, with `gh_host_share` 0.7 on the host that runs the loops.** What is left without the repeated
read, in seconds that `gh` ran per minute:

| Sample | All calls | The repeated read | Left | Of that, GraphQL |
|---|---|---|---|---|
| First | 223 | 106 | 117 | 29 |
| Second | 132 | 21 | 111 | 29 |
| Third | 195 | 28 | 167 | 32 |

At a share of 0.7 the line lets 63 s of GitHub's time through a minute. About 1 s of every call is its start, which is not
GitHub's time, so the 117 calls of a measured minute need about 33 s. Replayed for an hour on a simulated clock, they run
at 99% of their speed and wait at most 1 s. At the stock share of 0.45 they run at 66%. The first version of the line ran them
at 33%, because it counted labels and edits as content.

**What comes next is content.** One project alone posted 1,759 status comments in a day, up to 156 in an hour, for about 110
claims. GitHub allows 500 new comments an hour for the whole account. Step 2 edits one comment per run instead.

**Labels stay one request each.** They are not content, so they hold nothing up. One request that replaces the whole list
could drop a label a person adds in between.

## Steps

Each is one pull request that works alone.

1. **The line, and the read that caused this.** `chain/gh_line.py`; `github.run()` takes a turn, waits out a block and
   sends a refused call again; the issue list hands over its date; `pr-chain status` shows the counts. Test: 5 loops start
   20 pull requests at once against a fake GitHub that enforces every documented limit. No refusal, no lost call.
2. **Fewer calls.** One shared list read per project, one `ls-remote` per pass, one edited comment per run. A decision never
   rests on a shared list: what a look finds is chosen again on fresh answers. Test: requests per idle pass and per state
   change, counted by a fake GitHub.
3. **The `gh` stand-in** (#743): `bin/gh-stand-in`, put on PATH by `pr-chain gateway install`; the bypass check; the updater
   behind the line. The stand-in takes a turn and becomes the real `gh`, so its output is never read: a refusal of a typed call is
   not noted, and the call is not sent again. A call at a terminal waits `gh_board_wait_max_seconds`, one from
   a script `gh_wait_max_seconds`; after that it goes out uncounted and says so. The updater
   has no token, so its requests are in a line of their own (`anonymous`). Test: a hand-typed `gh` waits its turn; a call around
   the line is reported. Open: the board watchdog and the loop monitor on the chain host are not checked yet.
4. **The gateway service and MCP server** with the list of allowed calls (#744): `pr-chain gateway`. Only the MCP server has an
   environment of its own. Test: an official MCP client reads and comments; a merge is refused; the token appears in no answer,
   error or log. Open: the agents the kit starts do not get the MCP server yet; their sandbox has to let the socket through.
5. **One line for both computers.** The second host sends its calls through the first over SSH and falls back to its fixed
   share. Test: two hosts, one account, no refusal; the link breaks and calls go on.
6. **A GitHub App for background reads**, with its own quota. The owner has to create it. Test: reads use the app's
   counters.

Later: webhooks instead of polling. They need a public address.

## Settings

They live in `[tuning]`, next to the kit's other limits. GitHub's numbers above are the stock values of the `gh_limit_*`
settings; `docs/OPERATOR.md` lists every name, stock value and range.
