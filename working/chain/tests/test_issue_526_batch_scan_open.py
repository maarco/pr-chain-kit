"""#526: the batch scan reads shared claims of open PRs only.

Each claim read is a remote Git call, so listing closed and merged PRs turned every resume pass into hundreds of
serial network reads. Fake authority and fake PR listing: no git, no network."""
import atexit
import importlib.machinery
import importlib.util
import os
import pathlib
import shutil
import sys
import tempfile
import types

import fixture_config

tmp = pathlib.Path(tempfile.mkdtemp(prefix="batch-scan-open--prc"))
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
        self.kw = kw
        return list(self.rows)


# The gates stay out of this test: an admitted member is one its claim backs, and that is all it checks here.
latest_info_reads = []
gate_info_states = []


def latest_info(number):
    latest_info_reads.append(number)
    return {"number": number, "state": "CLOSED" if number == 7 else "OPEN", "headRefName": f"pr{number}",
            "baseRefName": pc.CFG.branch, "author": {"login": "owner"}}


def gate_state(_authority, _resource, _snapshot, number, info):
    gate_info_states.append(info["state"])
    return {"status": "BATCH-READY", "gate_head": f"h{number}"}


pc._shared_batch_latest_info = latest_info
pc._shared_batch_gate_state = gate_state



class CountingAuthority(FakeAuthority):
    def __init__(self, claims):
        super().__init__(claims)
        self.reads = []

    def read(self, resource):
        self.reads.append(resource.number)
        return super().read(resource)


listing = FakeListing([5, 6])
pc.gh_client = lambda: listing
authority = CountingAuthority({5: PARKED})
admitted = [m[0] for m in pc._shared_batch_open_members(authority, {"pr": None, "heads": {}})]
check("the scan lists open PRs only", listing.kw.get("state", "open"), "open")
check("the parked open PR is still admitted", admitted, [5])

# A stored batch member whose PR is no longer in the open listing is still read through its own path.
latest_info_reads.clear()
gate_info_states.clear()
listing = FakeListing([])
pc.gh_client = lambda: listing
authority = CountingAuthority({7: PARKED})
admitted = [m[0] for m in pc._shared_batch_open_members(authority, {"pr": 900, "heads": {"7": "h7"}})]
check("a stored batch member outside the open listing is still read", 7 in authority.reads, True)
check("closed stored member details are fetched once", latest_info_reads, [7])
check("closed stored member details reach gate validation", gate_info_states, ["CLOSED"])

if fails:
    print(f"{len(fails)} failed")
    sys.exit(1)
print("PASS issue #526 batch scan reads open PRs only")
