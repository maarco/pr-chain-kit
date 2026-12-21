# Build issue #{{ISSUE}}

You are a NEW agent. Implement the issue in {{DIR}}/issue.md. Worktree {{WT}}, branch {{BRANCH}}, cut from {{BASE_BRANCH}} at {{MAIN}}: edit only
inside it, keep notes in {{DIR}}. Do not push, post or merge. The script checks your commits, pushes them and opens the draft PR.

{{GUIDE}}

## What the script rejects
No test file in the change; anything uncommitted; an edit to a changelog file; an attribution footer; a new Ruff finding on a line you added;
no `{{FRAG_DIR}}/{{ISSUE}}.<section>.md` with one `- ` bullet that ends with `(#{{ISSUE}})`. A new feature also needs a `docs/specs/` file.

## Web UI work (anything under `{{FE}}/`)
- Reuse the project's own components and design tokens. No pills, accent bars, decorative borders or hardcoded colors.
- A UI reviewer must be able to SEE your change on a scratch stack that has no model provider and no second agent. When the
  change shows only with a live reply, a peer agent or a timed event, add or extend a browser proof in `tests/*.mjs` that stages those events
  and saves a screenshot of the changed behavior while it is happening. Without that, the UI review cannot pass and the PR waits on a person.

## Finish
Write {{DIR}}/build-report.md. The script puts `Fixes #{{ISSUE}}` above it and posts it as the public PR body: no local paths, no model names, no
quotes of any person. Exactly these sections, in this order:
`## Fix brief` with a line starting `Root cause:` and a line starting `Regression test:`. The merge gate rejects a bug-fix PR without both.
`## What changed` one line per file.
`## How to see it` the exact steps or proof command that shows the changed behavior, and the screenshot it saves. The UI reviewer follows it literally.
`## Checks run` each command with its result line, including the failing line of the test before the fix.
`## Not done` anything the issue asks for that this PR does not do, or `none`.

Its LAST line is exactly `BUILT` (everything committed, tree clean) or `BLOCKED <one-line reason>`. Your last output line repeats it.
If the defect does not reproduce after you followed the issue's own steps on every viewport and input it names, build nothing and end
`BLOCKED cannot reproduce`. That closes the issue with your `## Checks run` and `## Not done` as the comment, so list every attempt there.
