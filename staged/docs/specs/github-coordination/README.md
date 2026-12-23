# GitHub coordination and recoverable work

The [manifest](proposed/config.example.json) links the workflow, settings, models, prompts, GitHub, approval, environments and security sections. The [legacy configuration](existing/README.md) and the [attribute mapping](proposed/source-mapping.audit.json) show where each setting belongs. Use the [operator guide](../../OPERATOR.md) to initialize an installation for a repository.

### What owns the work?

[The proposed workflow](proposed/workflow.json) uses one operation to claim fresh work. Its key is the repository, the resource type (issue or PR), and its number. An open issue goes through the picker before acquisition. An eligible existing PR can go straight to acquisition. Both require the same ten-second ownership check before work starts.

Before recording a handoff, the controller reads the PR from GitHub again and verifies the issue link, author, head repository, open state and configured target branch. If Git cannot list the remote branches, issue reconciliation waits for a successful read before allowing a build.

A builder that opens or finds a PR already owns the issue. Handoff records the association and establishes ownership of the PR while retaining the issue claim. The worker verifies the PR generation, restores any confirmed PR checkpoint, then releases the issue conditionally and enters the PR chain. An independent selector encountering a PR created by a pending handoff reconciles that handoff. It cannot take the PR as fresh work while the handoff is outstanding.

Recovery conditionally replaces the observed stale generation. The replacement worker verifies its generation, restores the latest confirmed checkpoint when available and checks the branch and PR before resuming. The heartbeat and checkpoint services run alongside active work. Their default intervals are both fifteen minutes, and each records its own outcome.

A clean wait for CI or a person releases the active worker and records the wake condition. On wake, the scheduler reclaims and verifies the PR before continuing its saved stage. Stale-owner takeover only applies while a worker holds active ownership.

The original graph with its local PR claim is in the [existing snapshot](existing/flow.json). The [source mapping](proposed/source-mapping.audit.json) traces existing behavior and configuration sources. The proposed profiles and call budgets cover escalation, redesign and addendum. A fresh package installation generates three stock profiles. The example also includes the host-specific profile from the comparison.

### How to check the design

Run `python3 docs/specs/github-coordination/validate_config.py` to validate the graph and all 68 mapped configuration attributes. Run `python3 docs/specs/github-coordination/test_claim_refs.py -v` for the Git claim races and interrupted handoffs. The [acceptance checklist](review-checklist.md) includes runtime and deployment checks.

## Goal

Let multiple machines and future disposable environments work on the same repository without duplicating issue work. Make the current state and history visible in GitHub, recover work automatically after a worker disappears, and describe the complete setup through a manifest and focused JSON configuration files.

## The workflow before and after shared claims

These diagrams are simplified; actual routes depend on the PR, configuration, and checks. They are not a replacement for the current executable graph.

### Before #399: local coordination and split configuration

```mermaid
flowchart TD
    A["Loop: resume and select work"] --> B{"Eligible open PR?"}
    B -- Yes --> H["Local PR claim"]
    B -- No --> C["Select eligible issue"]
    C --> D["Local issue claim"]
    D --> E["Builder works in local worktree"]
    E --> F["Validate, push branch, open draft PR"]
    F --> H
    H --> I["Update branch / CI"]
    I --> J["Review"]
    J -- Fail --> K["Fix"]
    K --> J
    J -- Pass --> L["Audit"]
    L -- Fail --> K
    L -- Pass --> M["UI review when needed"]
    M --> N["Human gate when required"]
    N --> O["CI and landing"]
    O --> P["Merge one PR or use batch mode"]
    CFG["flow.json + TOML + model / command files + defaults"] -.-> A
    GH["GitHub: PRs, labels, comments, checks"] -.-> A
```

Before #399 the issue builder called the local claim primitive with an issue key. The PR graph called the same primitive with a PR key. Its locks and most run state lived in one work directory. The builder normally pushed after it completed its work; local claims did not arbitrate between separate machines. GitHub labels, comments, approval history, draft PRs, and CI checks were already in use. `chain/flow.json` described the PR chain, while issue intake and some other behavior remained in Python and settings were spread across several sources.

### What runs now: shared claims on several machines

```mermaid
flowchart TD
    Stop{"Stop requested?"} -- Yes --> End["Stop"]
    Stop -- No --> Scan["Select work"]
    Scan -- "Eligible issue" --> Pick["Apply issue intake policy"]
    Pick -- "Picked" --> Claim["Acquire shared claim for selected issue or PR"]
    Scan -- "Eligible PR" --> Claim
    Pick -- "Retained eligible PR" --> Claim
    Scan -- "No eligible work" --> Scout["Scout if enabled and due, or idle"]
    Claim -- "Won" --> Verify["Wait 10 seconds and verify ownership"]
    Claim -- "Owned by another worker" --> Skip["Skip"]
    Scan -- "Suspected stale" --> Recover["Conditionally transfer observed generation"]
    Recover -- "Transferred" --> Verify
    Recover -- "Outcome unknown" --> Retry["Reconcile and retry automatically"]
    Verify -- "Lost claim, or the repository is full" --> Skip
    Verify -- "Confirmed issue" --> Restore["Restore last confirmed issue checkpoint if present"]
    Restore --> Reconcile{"Reconcile issue, branch and linked PR"}
    Verify -- "Confirmed PR" --> PRRestore["Restore PR checkpoint and reconcile the owned PR"]
    Reconcile -- "Issue without PR" --> Preflight["Check the issue against main and open PRs"]
    Preflight -- "Still needed" --> Build["Build, validate and open draft PR"]
    Preflight -- "Fixed, duplicate or superseded" --> Closed["End run"]
    Preflight -- "An open PR covers it" --> Skip
    Reconcile -- "Issue with matching open PR" --> Handoff["Establish PR ownership and retain issue claim"]
    Build --> Handoff
    Handoff -- "PR already owned" --> Join["Link secondary issue and keep current PR owner"]
    Handoff -- "PR claim established" --> VerifyPR["Wait 10 seconds and verify PR ownership"]
    VerifyPR --> RestorePR["Restore confirmed PR checkpoint if present"]
    RestorePR --> Release["Conditionally release linked issue"]
    Release --> Run["Check stop, then run or resume PR chain"]
    PRRestore -- "Open PR" --> Resume["Select verified continuation or start PR chain"]
    Resume -- "New run" --> Run
    Resume -- "Saved continuation" --> Continue["Resume eligible review or landing stage"]
    Reconcile -- "Closed or merged" --> Closed
    PRRestore -- "Closed or merged" --> Closed
    Run --> Review["Review and audit"]
    Review -- "Actionable failure" --> Fix["Fix"]
    Fix --> Review
    Fix -- "Disputes a finding of the script" --> Escalation["Escalation agent"]
    Escalation -- "The fixer is right" --> Review
    Escalation -- "Unclear or not right" --> Person["Wait for a person"]
    Review -- "Rested 6 times in one area" --> Redesign["Redesign agent"]
    Redesign -- "New approach" --> Review
    Redesign -- "Two tries failed" --> Stuck["Stop and file an issue"]
    Review -- "Passed" --> UI["UI review when required"]
    UI -- "Needs changes" --> UIFix["UI fix"]
    UIFix --> UI
    UI -- "Ready" --> Gate["Apply configured approval policy"]
    Gate -- "Human required or agent uncertain" --> Human["Wait for human approval"]
    Human -- "Approved for current head" --> CI["Check CI and landing mode"]
    Gate -- "Gate satisfied or optional" --> CI
    CI -- "Individual" --> Land["Merge eligible PR"]
    CI -- "Batch" --> Batch["Mark batch-ready"]
    Batch --> BatchPR["One batch PR merges all ready PRs"]
```

After a lost response the publisher reconciles the operation before issuing another conflicting write. A worker that loses connectivity may resume only after proving it still holds the current generation. While work is active the supervisor records heartbeats, progress and confirmed checkpoints separately. A returning worker can recover only what reached the remote checkpoint.

## GitHub capabilities identified in review

- A controller acquires a resource with an expected-absent ref, then advances a checkpoint and the ownership record in one conditional push. Both a GitHub race and a GitHub checkpoint recovery exercise used temporary refs in a private sandbox. See the [coordination acceptance checks](review-checklist.md).
- GitHub also offers [atomic GraphQL reference updates](https://docs.github.com/en/graphql/reference/git#updaterefs). Issue fields, labels, comments and PR operations use separate APIs. The publisher persists the intent for these operations before dispatch and records a receipt after confirmation. An ambiguous result can hold the resource until GitHub provides enough evidence.
- [GitHub Actions concurrency](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency) can serialize jobs with a shared key if those jobs run inside Actions; it does not coordinate the existing independent local processes by itself. [Self-hosted runners](https://docs.github.com/en/rest/actions/self-hosted-runners) can expose registered runners and their online/busy state, but do not discover unregistered installations.
- [Issue fields](https://docs.github.com/en/issues/tracking-your-work-with-issues/using-issues/managing-issue-fields) can hold user-visible metadata. [Check runs](https://docs.github.com/en/rest/checks/runs) can display commit-specific stage outcomes, subject to GitHub App permissions. Neither is an exclusive issue claim.
- Webhooks may reduce polling but need delivery verification, idempotent processing and reconciliation. Native merge queues and Actions artifacts may be useful in some deployments; availability, permissions, retention, and differences from the existing batch flow must be verified.

## Transition

The owner will disable new issue building in the existing environments and let work already in progress finish before switching. Start the new system fresh; a migration path for the existing settings is not required.

## Configuration and discovery

- A JSON manifest references focused configuration files. The workflow file describes the graph: each step has a block with its behavior, settings, possible outcomes and transitions. The complete set includes models, labels, heartbeat and checkpoint timing, recovery policy, repository configuration, and discovered environments. The existing `chain/flow.json` is a starting point, not a commitment to retain its current shape.
- It describes the repository and discovered environments managing it, so an agent can understand the setup from the configuration. Discovery should identify the machine or environment and its last observed activity without requiring hand-maintained host lists. The proposed registry and update policy are recorded in [environments.json](proposed/environments.json).
- Existing chain stages include review, fix, audit, UI review, human gate, CI, and merge. Each stage must be represented rather than hidden in implementation defaults. The user wants no manual steps in claim recovery; the existing human approval gate remains a workflow stage and is not removed by that requirement.
- Maximize automation while allowing the owner to build trust gradually. The gate must be configurable so screenshot approval can eventually be delegated to a more capable model rather than always waiting for a person. Keep the current human gate until the owner chooses to delegate it; configure the reviewing model, decision rules, and handling of uncertainty. Record the decision and supporting evidence in GitHub. Do not assume every human decision can be reduced to screenshot approval.

### Configuration coverage and discovery contract

- Inventory `pr-chain.toml`, `chain/flow.json`, model and command definitions, prompts, environment variables, command-line overrides, and behavior hardcoded in Python. The configuration set must account for each applicable source, including issue intake and build, resume, PR scheduling, review, fix, audit, UI, human gate, CI, landing, limits, sandbox, and update behavior. State explicitly which values are configurable and which are implementation contracts.
- Define a versioned JSON schema, validation errors, configuration location, and when running workers reload changes. A reader must be able to determine the effective settings and the configured flow from the document. Secrets must be referenced securely, not embedded in shared JSON or published to GitHub.
- The owner wants discovered environments represented in this JSON. Concurrent discovery updates need a safe update protocol so machines do not overwrite one another's discoveries or policy changes. Give the publisher ownership of the discovered records in the environment file. Keep policy changes and registrations under separate authorization, with registration time, last observed activity, identity and stale status. On startup and each scheduler lap, the environment loads the registry from its configured ref and refreshes the records displayed with its config. The publisher updates one authenticated registration against the last observed commit and reapplies it after a conflict. If the ref cannot be read, retain the last snapshot and mark visibility unknown.
- Discovery does not by itself authorize a machine to claim issues, publish checkpoints, or merge. Define how an environment authenticates, registers, is authorized and later retires, and what is safe to expose in public repositories.
- Specify repository-wide scheduling and limits across environments, including PR concurrency and open-PR caps; current local limits cannot enforce a global cap by themselves.

## Issue claim and work

1. Scan open issues and exclude those with an existing claim, subject to stale-claim recovery below.
2. Acquire a shared claim. Its ID is the UTC timestamp represented as a millisecond value, not a separate timestamp and ID; record it on the issue. The first claim wins; a populated claim must not be overwritten by a normal claim attempt.
   Issue and pull-request resource numbers in shared claims must be positive integers; deserialization rejects fractional numbers instead of changing the resource identity.
3. Wait 10 seconds, then read the authoritative claim and match the run and ownership generation. Two machines can generate the same visible timestamp, so the timestamp alone cannot identify the winner.
4. Record identifying metadata, including machine or environment, process or run, branch, and start time. Start work only after the claim is verified.
5. Send a heartbeat every 15 minutes reflecting actual worker health. Three missed heartbeats, about 45 minutes, mark the claim potentially stale. A heartbeat is distinct from evidence of progress.
6. Save recoverable work on the interval in `workflow.json` under `parallel_services.checkpoint.interval_seconds`. It defaults to 900 seconds and can be tuned independently of the heartbeat. The controller snapshots staged, unstaged and explicitly allowed untracked files and records the last confirmed remote checkpoint. Changes made after that checkpoint can be lost. The [recovery protocol](recovery-design.md#checkpoint-format-and-restoration) describes restoration. The [verification record](review-checklist.md) lists the transport and permission checks completed so far.
7. When a draft PR exists, record its identity and keep its state in sync with the issue. Complete the normal checks and review before merging.

## Automatic recovery

- After three missed heartbeats, automatically investigate the stale claim and recover from the latest successfully pushed checkpoint; no manual recovery step is intended.
- A missed heartbeat may mean the machine is dead or merely disconnected. Design takeover so only one worker is authorized to continue publishing; an old worker returning after a takeover must detect lost ownership and stop publishing. Preserve divergent local work for inspection.
- A new worker should resume an existing PR when appropriate instead of creating a duplicate. If no checkpoint exists, record that fact and define how to restart safely.
- The controller claims an issue or PR using a conditional Git reference update. The ten-second recheck verifies that the same generation still owns the work. GitHub issue fields display that ownership. In the two-host rehearsal one host acquired the claim, the second skipped it while live, and that second host later restored the first host's checkpoint and completed the same PR after three missed heartbeats. [Recovery design](recovery-design.md)
- Timestamp IDs can collide across machines or disagree due to clock skew. Retain the requested timestamp as the visible claim ID, but design and test how to distinguish simultaneous claims without changing its meaning.
- Coordinate PR stages as well as issue building. Define an atomic or otherwise safe issue-to-PR handoff, including a crash after branch push or PR creation but before the issue records the PR. Reconcile existing linked, closed, or merged PRs and issues linked to multiple PRs before starting or reopening work.
- A durable checkpoint needs a defined artifact contract: capture policy for staged, unstaged, and untracked work; an attempt-specific ref; the confirmed remote commit; and a way to reconcile an upload whose outcome is unknown. Verify a checkpoint before restoration. Never promise to recover work that was never successfully saved remotely. Prevent accidental publication of credentials or private data.
- On GitHub or coordination-service outage, define a safe automatic retry and reconciliation strategy. Inability to read a claim is unknown, not proof it is empty. Do not silently launch duplicate work or publish under unverified ownership. Distinguish worker liveness, agent progress, and connectivity; a surviving supervisor must not disguise a stuck agent as productive work.
- Conditional reference updates can enforce expected values for refs in their transaction; they cannot by themselves enforce ownership of unrelated GitHub API actions. Define a publish authority or another enforceable fencing scheme for every mutating path, including checkpoints, PR creation or edits, labels, comments, and merging. Test old and returning workers, and constrain credentials so bypassing the protocol is not silently allowed.

## GitHub visibility

- Use issue fields for claim ID, heartbeat time, machine or environment, worker details, branch, PR, and checkpoint metadata, subject to supported field types and API behavior.
- Use labels for current stage and blockers, including review, fix, audit, UI review, human gate, and needs-person states. Add and remove labels as stages change so GitHub's activity history records transitions. Preserve existing status conventions where appropriate.
- Post a comment when a stage such as review starts, and periodic activity or checkpoint updates to the issue and PR. The discussed starting point is every 15 minutes; make it configurable. Record stage transitions through label changes and GitHub activity history. Do not treat an automatic heartbeat as proof that the agent is making progress; avoid excessive noise or API limits.
- A review duration of 30 minutes or one hour was raised as a possibility, not selected as a hard timeout. Make stage timing configurable and decide separately how a slow or stuck review should be handled.
- GitHub issue fields do not apply directly to pull requests. Use PR labels for state and an appropriate PR description or timeline record for detailed metadata and checkpoints; the proposed publisher records stage events in timeline comments with stable operation identifiers.
- GitHub is intended as the shared control surface and record of issue and PR activity, allowing the machinery underneath to remain unobtrusive. Design durable state, stage changes, recovery, and configuration discovery around that goal rather than relying on a single computer's local state. Keep secrets, credentials, and private machine information out of fields, comments, and pushed checkpoints. Respect repository visibility.
- Define a canonical, versioned record of ownership, current stage, retries, findings and decisions sufficient for another environment to resume. Labels, issue fields, and PR updates are separate GitHub operations, so define idempotent event IDs and a reconciler for partial or reordered updates. Preserve human-authored labels and PR content; support one PR linked to multiple issues. Configure field types, identifiers, permissions, and visibility; a hidden or inaccessible field must not be interpreted as an empty field.
- Screenshot delegation must be opt-in and bound to the exact reviewed PR head and evidence. Record the model's decision separately from a person's approval; uncertainty, failure, or a moved head must not be treated as approval. Keep existing human-only gates unless explicitly delegated, and do not equate an agent's screenshot verdict with GitHub code-review approval.

## Cutover and acceptance criteria

### Drain the existing environments

1. On each machine running the old chain for this repository, turn off issue building on the board's Config page. Confirm that machine's configured work directory contains `NO-BUILD`. Leave its loop running while existing builds and PRs finish. A builder already running can still open a draft, so check the PR list again after it exits.
2. On each host, run `pr-chain status` with the same configuration as its loop. For issues still marked `building`, inspect `<work>/issues/<number>/STATE.json`, the worker process and its branch. Use `ps -axo pid,ppid,command` to identify the loop, its children and independently started chains for this repository. Include untagged commands started by hand. An idle process list alone misses parked work.
3. Reconcile those reports with the repository's open PRs. The following read lists every page and includes the current head. For a PR parked in `WAITING-CI`, inspect `gh pr checks NUMBER --required --repo OWNER/REPO`. Follow `AWAIT-HUMAN`, `READY`, `LAND-STOPPED` and `BATCH-READY` through the existing gates and landing mode. Record the disposition of each chain-owned PR, including batch PRs.

   ```sh
   gh api --paginate 'repos/OWNER/REPO/pulls?state=open&per_page=100' \
     --jq '.[] | [.number, .head.sha, .head.ref, .title] | @tsv'
   ```

4. When the last chain-owned PR and build have finished, disable the old loops and their automatic restart on every host. Check processes again, including any Git push or GitHub publisher still running, and repeat the repository inventory. Retire the old publishing access before starting the new controllers with their own credentials. If a registered host is offline, verify its old credentials can no longer publish before cutover. Start the new configuration fresh once these checks pass.

Acceptance requires observable outcomes, not just running scenarios:

- Two or more independent machines racing for an unclaimed issue produce one valid owner, including delayed writes and identical millisecond timestamps. The first successful shared claim wins.
- A live worker updates its heartbeat every configured interval; three missed 15-minute heartbeats trigger the configured stale path. A disconnected or returning former owner cannot publish after a successful takeover.
- Killing a worker after a confirmed checkpoint allows another environment to restore that checkpoint and resume the correct issue or PR without a duplicate PR. Failed or ambiguous uploads never appear as confirmed checkpoints.
- Interrupted GitHub updates are retried and reconciled without erasing unrelated labels, duplicating progress comments, or silently approving a changed head.
- The owner can read the manifest and its validated JSON files to determine the configured workflow, stage settings, repository, and discovered environment records. A concurrent registration must not overwrite policy or another registration.
- Default human approval continues to work. Explicitly enabled agent screenshot approval records the exact head, evidence and decision; uncertain or failed review is never reported as a pass.

## Verification before implementation is considered complete

Test simultaneous claims, delayed writers, timestamp collisions, network partitions, a worker that dies or hangs, stale takeover and a returning old worker, rejected or interrupted pushes, checkpoint restoration, existing PRs, GitHub outages and rate limits, and label/metadata consistency across issue and PR. Exercise the design across at least two independent environments. No fixed 60-minute limit should be required merely to detect a dead worker.
