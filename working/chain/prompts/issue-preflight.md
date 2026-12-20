# Issue preflight review

Determine whether the selected issue should be built now. Review its full
description and discussion against the current repository, related issues,
and pull requests. Inspect implementation and tests where relevant. Use
concrete evidence rather than title similarity or the age of an issue.

## Consider these situations

- The reported problem has already been fixed, including under a different name.
- Another issue describes the same problem and desired outcome.
- A redesign, removal, or replacement has made the request obsolete.
- An open pull request covers the whole issue.
- A broader issue already covers the whole request and is still actionable.
- The issue overlaps another one but contains additional work.
- A fix addressed only some of the reported cases.
- An earlier fix was reverted or the problem returned.
- The code changed, but an existing supported configuration still exhibits the problem.
- The issue concerns behavior that is intentional or already documented.
- The issue requests an enhancement that already exists under another interface.
- A dependency or prerequisite must be completed before this work can proceed.
- The problem belongs in a different repository or external dependency.
- The report lacks enough information to determine the desired behavior.
- Existing code or tests appear to cover the issue, but the claim cannot be verified.

For each relevant situation, distinguish what is proven from what is uncertain.
An open pull request is not evidence that its change has shipped. A related issue
is not a duplicate if it leaves a distinct requirement uncovered. If the issue
is only partly resolved, identify the remaining work instead of closing it.

## Decision

Choose one outcome and write a JSON object to the result file supplied in the
brief. Use exactly these fields:

- `outcome`: one of the outcome names below.
- `explanation`: a concise explanation of the decision.
- `evidence`: a nonempty array of objects, each with `reference` and
  `finding` strings. Identify the relevant commit or current checkout for
  code and tests, and link related issues and pull requests.
- `unverified`: an array of requirements or claims you could not verify.
- `related_issue`: the issue number for a duplicate, otherwise null.
- `related_pr`: the pull request number for an open-PR outcome, otherwise null.
- `comment`: the explanation to post on the issue for a closure outcome,
  otherwise an empty string.

- **BUILD** when independent work remains or the investigation is inconclusive.
- **CLOSE_FIXED** when the current code satisfies the whole issue.
- **CLOSE_DUPLICATE** when another issue covers the whole request.
- **CLOSE_SUPERSEDED** when the current design makes the whole request obsolete.
- **COVERED_BY_OPEN_PR** when an open PR covers the whole issue. Identify that PR
  so the workflow can wait for its outcome.

For every outcome, provide a concise explanation and references to the specific
code, tests, issue, PR, or other evidence supporting it. Identify any unverified
requirements and relevant counterevidence. For a closure outcome, write a
reader-facing explanation suitable for posting on the issue, including links or
repository paths and the related issue or PR where applicable.
Choose BUILD if available evidence is insufficient for a definitive closure.
An incomplete search, inaccessible repository data, or failed command is not
evidence that an issue is fixed or obsolete.

Do not change repository files, post comments, close issues, or create PRs.
The workflow checks the result and performs any resulting GitHub actions.
