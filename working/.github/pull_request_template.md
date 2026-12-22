Fixes #

## Fix brief
<!-- Required on every PR: review and the merge gate fail without it. Write two lines below this comment:
Root cause: where the wrong behavior is produced and why (for a new feature, what is missing)
Regression test: the test file and what it asserts
-->

## How to see it
<!-- The exact steps or command that shows the change. UI work: name the screenshot it saves. -->

## How it was checked
<!-- Test files run, and for board changes a screenshot. New behavior gets a test in chain/tests/. -->

- [ ] `for t in chain/tests/test_*.py; do python3 -B "$t"; done` passes
- [ ] A user-visible change adds `changes/<issue>.<added|changed|fixed>.md`; `CHANGELOG.md` is not edited
- [ ] No real account names, hostnames, home paths or tokens in code, docs, tests or screenshots
