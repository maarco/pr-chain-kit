"""#464 stale claim: a local BATCH-READY cache is a merge candidate only while its shared claim still backs it.

_shared_batch_open_members decides which members the batch may merge. The batch body then plans every OPEN PR that
batch_ready() lists (the local STATE.json cache), so a member the claim no longer backs must be gone from batch_ready()
after the preflight, and the valid members must still be admitted. Fake authority and fake PR listing: no git, no
network, runs in seconds."""
import atexit
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import shutil
import sys
import tempfile
import types
from unittest.mock import patch

import fixture_config

tmp = pathlib.Path(tempfile.mkdtemp(prefix="stale-claim--prc"))
atexit.register(shutil.rmtree, tmp, True)
root = pathlib.Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_WORK"] = str(tmp / "work")
os.environ["PR_CHAIN_WT_ROOT"] = str(tmp / "wt")
(tmp / "nogh").mkdir()  # no test reaches GitHub: a gh that always fails sits first on PATH
(tmp / "nogh" / "gh").write_text("#!/bin/sh\necho 'gh is stubbed in tests' >&2\nexit 1\n")
(tmp / "nogh" / "gh").chmod(0o755)
os.environ["PATH"] = str(tmp / "nogh") + os.pathsep + os.environ.get("PATH", "")
loader = importlib.machinery.SourceFileLoader("prchain", str(root / "bin/pr-chain"))
sys.dont_write_bytecode = True
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader("prchain", loader))
loader.exec_module(pc)
# chain/ is on sys.path once pr-chain has loaded
shared_authority = importlib.import_module("shared_authority")
ClaimLifecycle = shared_authority.ClaimLifecycle
ResourceIdentity = shared_authority.ResourceIdentity
ResourceKind = shared_authority.ResourceKind

assert str(pc.WORK).startswith(str(tmp)), pc.WORK
pc.log = lambda m: None
fails = []
WAITING, CLAIMED, WORKING, RELEASED = (ClaimLifecycle.WAITING, ClaimLifecycle.CLAIMED,
                                       ClaimLifecycle.WORKING, ClaimLifecycle.RELEASED)
PARKED = (WAITING, "status:BATCH-READY", "seed-environment")  # a finished chain's claim, parked for the batch


def check(name, got, want):
    ok = got == want
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f": got {got!r}, want {want!r}"))
    if not ok:
        fails.append(name)


class FakeAuthority:
    """The read side of SharedAuthority: one claim per PR, None where the PR has no claim."""

    def __init__(self, claims):
        self.by_ref = {}
        for number, (lifecycle, wake, env) in claims.items():
            record = types.SimpleNamespace(lifecycle=lifecycle, wake_condition=wake, pending_effect=None,
                                           owned_branch_ref=f"refs/heads/pr{number}", generation=1,
                                           environment_id=env, run_id=f"run-{number}")
            ref = ResourceIdentity(pc.REPO, ResourceKind.PR, number).ref
            self.by_ref[ref] = types.SimpleNamespace(record=record, oid=f"oid{number}")

    def read(self, resource):
        return self.by_ref.get(resource.ref)


class FakeListing:
    """gh_client().prs(): the PR rows the capped open-PR listing returns, with the keys the batch reads."""

    def __init__(self, listed):
        self.rows = [{"number": n, "baseRefName": pc.CFG.branch, "headRefName": f"pr{n}", "state": "OPEN"}
                     for n in listed]

    def prs(self, **kw):
        return list(self.rows)


# The gates stay out of this test: an admitted member is one its claim backs, and that is all it checks here.
pc._shared_batch_latest_info = lambda n: {"number": n, "state": "OPEN", "headRefName": f"pr{n}",
                                          "baseRefName": pc.CFG.branch, "author": {"login": "owner"}}
pc._shared_batch_gate_state = lambda authority, resource, snapshot, number, info: {"status": "BATCH-READY",
                                                                                   "gate_head": f"h{number}"}


def local_status(n):
    return json.loads(pc.state_path(n).read_text()).get("status")


def scenario(local, claims, listed, heads=()):
    """local: PRs whose STATE.json says BATCH-READY. claims: PR -> (lifecycle, wake, environment). listed: PRs in the
    open-PR listing. heads: PRs the stored batch lists as members. Returns (admitted PRs, batch_ready() PRs)."""
    shutil.rmtree(pc.WORK / "prs", ignore_errors=True)
    for n in local:
        pc.set_state(n, status="BATCH-READY", gate_head=f"h{n}")
    pc.gh_client = lambda: FakeListing(listed)
    batch = {"pr": 900, "heads": {str(n): f"h{n}" for n in heads}}
    try:
        admitted = [m[0] for m in pc._shared_batch_open_members(FakeAuthority(claims), batch)]
    except RuntimeError as exc:  # a raise fails the whole lap, so every member goes on with it
        return f"raised: {str(exc)[:90]}", None
    return admitted, sorted(pc.batch_ready())


# (a) local BATCH-READY, no shared claim at all
check("no claim: the valid member goes on, the bad one does not",
      scenario(local=[1, 2], claims={2: PARKED}, listed=[1, 2]), ([2], [2]))
check("no claim, batch member: the valid member goes on, the bad one does not",
      scenario(local=[1, 2], claims={2: PARKED}, listed=[1, 2], heads=[1]), ([2], [2]))
check("no claim, the only batch member: nothing is admitted, the bad one leaves the cache",
      scenario(local=[1], claims={}, listed=[1], heads=[1]), ([], []))

# (b) local BATCH-READY, shared claim actively held by another environment (not parked for the batch)
for lifecycle in (CLAIMED, WORKING):
    check(f"held {lifecycle.value} by another environment: the held member does not go on, the valid one does",
          scenario(local=[1, 2], claims={1: (lifecycle, "", "other-environment"), 2: PARKED}, listed=[1, 2]),
          ([2], [2]))

# (c) local BATCH-READY, shared claim waiting on a status other than BATCH-READY
for status in ("RESTING", "NEEDS-PERSON", "AWAIT-HUMAN", "STUCK"):
    check(f"parked {status}: the member does not go on, the valid one does",
          scenario(local=[1, 2], claims={1: (WAITING, f"status:{status}", "other-environment"), 2: PARKED},
                   listed=[1, 2], heads=[1]), ([2], [2]))
    check(f"parked {status}: the local cache follows the claim", local_status(1), status)

# (d) local BATCH-READY, shared claim released
check("released: the member does not go on, the valid one does",
      scenario(local=[1, 2], claims={1: (RELEASED, "", "other-environment"), 2: PARKED}, listed=[1, 2], heads=[1]),
      ([2], [2]))

# A local BATCH-READY PR outside the capped open-PR listing is still a merge candidate for the batch body
check("unlisted, parked RESTING: the member does not go on",
      scenario(local=[1, 2], claims={1: (WAITING, "status:RESTING", "other-environment"), 2: PARKED}, listed=[2]),
      ([2], [2]))
check("unlisted, no claim: the member does not go on",
      scenario(local=[1, 2], claims={2: PARKED}, listed=[2]), ([2], [2]))

# control: a claim parked on BATCH-READY is admitted and keeps its cache
check("parked BATCH-READY on both: both are admitted",
      scenario(local=[1, 2], claims={1: PARKED, 2: PARKED}, listed=[1, 2]), ([1, 2], [1, 2]))

# A failed cache reconciliation must not put that rejected member back into the planner's disk-backed candidate set.
shutil.rmtree(pc.WORK / "prs", ignore_errors=True)
for number in (1, 2):
    pc.set_state(number, status="BATCH-READY", gate_head=f"h{number}")
planned = []
rows = {number: {"number": number, "state": "OPEN", "isDraft": False, "headRefOid": f"h{number}",
                 "headRefName": f"pr{number}", "baseRefName": pc.CFG.branch, "labels": [],
                 "reviewDecision": "APPROVED"} for number in (1, 2)}
with patch.multiple(pc, BATCH=pc.WORK / "batch.json", DRY=False,
                    gh_client=lambda: FakeListing([1, 2]), pr_info=lambda number: rows[number],
                    branch_head=lambda info: info["headRefOid"], exclusion=lambda *_args: None,
                    batch_plan=lambda _batch, _live, ready, *_args: planned.append(sorted(ready)), log=lambda *_args: None), \
        patch.object(pc, "write_json_atomic", side_effect=PermissionError("cache denied")):
    members = pc._shared_batch_open_members(
        FakeAuthority({1: (WAITING, "status:RESTING", "env-1"), 2: PARKED}),
        {"pr": None, "heads": {}},
    )
    pc._batch_step_body(types.SimpleNamespace())
check("unwritable stale cache is never sent to the batch planner", planned, [[2]])

print("\nFAILED: " + ", ".join(fails) if fails else "\nall stale claim checks passed")
sys.exit(1 if fails else 0)
