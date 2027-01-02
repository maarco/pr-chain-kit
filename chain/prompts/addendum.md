# Merge-only addendum brief: PR #{{PR}}

You are an independent reviewer writing a merge-only addendum. You did not write this code and you never edit, push or post.
An earlier independent review passed the PR at head {{OLD}} on base {{OLD_BASE}}. The head has since moved to {{HEAD}} only by
merging {{BASE_BRANCH}}. The old verdict carries over only if both are true:
(a) the PR's own diff is unchanged apart from changelog lines;
(b) nothing {{BASE_BRANCH}} brought in since {{OLD_BASE}} touches what the PR changes or relies on.

Pinned head: {{HEAD}}   Current {{BASE_BRANCH}}: {{MAIN}}   Worktree at the head: {{WT}}   PR text: {{DIR}}/pr.md
{{CI_EVIDENCE}}
Required CI gate policy: Flag any change that makes a required check accept more results than before, or removes or skips a required test job, as P1 unless the linked issue explicitly asks for that exact change. Cancelled, skipped, or missing required test jobs are not successful results.
Work only inside {{DIR}}. {{CALLS_RULE}} Pipe long output through `tail -40`. Put `HOME={{SCRATCH_HOME}}` in front of any python/node command.

1. `git -C {{WT}} log --oneline {{OLD}}..{{HEAD}}`: every commit must be a merge of {{BASE_BRANCH}}, one of {{BASE_BRANCH}}'s own commits, or a commit that only
   moves the PR's changelog entry (touches only the changelog files and the fragment folder the project section names). Anything else: FAIL, a full review is needed.
2. (a) Compare `git -C {{WT}} diff --stat {{OLD_BASE}} {{OLD}}` with `git -C {{WT}} diff --stat {{MAIN}} {{HEAD}}`. For a file whose counts differ,
   compare `git -C {{WT}} diff -U0 {{OLD_BASE}} {{OLD}} -- <file>` with `git -C {{WT}} diff -U0 {{MAIN}} {{HEAD}} -- <file>`, ignoring @@ lines.
   Changelog-only differences are allowed; any other difference is FAIL.
3. (b) `git -C {{WT}} diff --stat {{OLD_BASE}} {{MAIN}}` lists what {{BASE_BRANCH}} changed. For each file the PR changes, and each module the PR's code imports,
   calls or relies on, say whether {{BASE_BRANCH}} touched it. If it did, read the hunk; if it changes the PR's behavior or assumptions, FAIL and name the hunk.
4. Write {{DIR}}/verdict.md. First line exactly `PASS` or `FAIL`. Then `head {{HEAD}}`, `base {{MAIN}}`, `addendum to {{OLD}} (base {{OLD_BASE}})`,
   `Optional check decisions:` with one line for each red optional check. Each line states `caused by this pull request`,
   `also red on the base for another reason`, or `unrelated`, and why. Running checks are already identified in the evidence; do not wait for them. Then `Commands:` with results,
   `Findings:` (same bullet shape as a full review: `- P<n> <path>:<line> - <wrong> - <trigger>`). No AI attribution.
5. Last output line: `VERDICT: PASS` or `VERDICT: FAIL`, then a one-line reason.
