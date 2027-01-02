"""Batch landing ([land] mode = "batch"): real git in a scratch repo, an in-process fake gh, no network, no agents."""
import fixture_config  # noqa: E402,I001
import atexit, contextlib, importlib.machinery, importlib.util, json, os, pathlib, re, shutil, subprocess, sys, tempfile, time, types

if (sys.platform == "darwin" and os.environ.get("PR_CHAIN_SLOW_TESTS") != "1"
        and "--collect-only" not in sys.argv):
    # Every scenario makes real claims in a local git remote: about a minute on Linux, more than ten on macOS.
    print("skipped on macOS (slow: thousands of git processes); set PR_CHAIN_SLOW_TESTS=1 to run it")
    sys.exit(0)

tmp = pathlib.Path(tempfile.mkdtemp(prefix="batch--prc"))
atexit.register(shutil.rmtree, tmp, True)
GIT_TEMPLATE = tmp / "git-template"
GIT_TEMPLATE.mkdir()
root = pathlib.Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_WORK"] = str(tmp / "work")
os.environ["PR_CHAIN_WT_ROOT"] = str(tmp / "wt")
# no test reaches GitHub: a gh that always fails sits first on PATH
(tmp / "nogh").mkdir(); (tmp / "nogh" / "gh").write_text("#!/bin/sh\necho 'gh is stubbed in tests' >&2\nexit 1\n"); (tmp / "nogh" / "gh").chmod(0o755)
os.environ["PATH"] = str(tmp / "nogh") + os.pathsep + os.environ.get("PATH", "")
loader = importlib.machinery.SourceFileLoader("prchain", str(root / "bin/pr-chain"))
sys.dont_write_bytecode = True
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader("prchain", loader)); loader.exec_module(pc)
__import__("gh_legacy").legacy(pc)  # its gh_json stubs answer the GitHub client too (#353)
assert str(pc.WORK).startswith(str(tmp)), pc.WORK
if "--collect-only" in sys.argv:
    importlib.import_module("pytest").skip(
        "batch landing scenarios run as a standalone test script", allow_module_level=True
    )
import config, merge_flow  # noqa: E402,E401  on sys.path once pr-chain is loaded
import shared_authority, shared_batch, shared_checkpoint, shared_steps  # noqa: E402,E401  a BATCH-READY PR is a shared claim
fixture_config.start_at_pr_steps()  # runs begin at the per-PR steps, not at the GitHub pick steps
config.SHARED_CONFIG["workflow"]["ownership_verification"]["wait_seconds"] = 0  # the origin is local: nothing to wait for
pc.shared_validate_repository = lambda: None  # World's origin is a local bare repo, not github.com/<slug>

# #464 regression cases are active checks now, rather than quarantined known gaps.
KNOWN_GAPS = set()
fails, gaps = [], []
pc.log = lambda m: None
def check(name, got, want):
    ok = got == want
    if name in KNOWN_GAPS:
        gaps.append(name)
        if ok:
            print(f"FAIL {name}: passes now; take it out of KNOWN_GAPS (#464)"); fails.append(name)
        else:
            print(f"gap  {name} (#464)")
        return
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f": got {got!r}, want {want!r}"))
    if not ok: fails.append(name)

LEDGER_ROWS = []  # every ledger row any section writes
_ledger = pc.ledger
def _record(**kw):
    LEDGER_ROWS.append(dict(kw))
    _ledger(**kw)
pc.ledger = _record
ORIG = dict(pc.__dict__)
REAL_SH = pc.sh
REPO = pc.REPO
REQUIRED = list(pc.kit.CHECKS)
WRITES = ("create", "close", "ready", "edit", "review", "merge", "comment", "rerun")


def ok_proc(out="", rc=0, err=""):
    return types.SimpleNamespace(returncode=rc, stdout=out, stderr=err)


class World:
    """A bare origin, the chain's checkout, a second clone that plays the PR authors, and a fake GitHub."""
    count = 0

    def __init__(self, base_age_hours=0):
        World.count += 1
        d = tmp / f"world{World.count}"
        self.up, self.dev, self.repo = d / "up.git", d / "dev", d / "checkout"
        subprocess.run(
            ["git", "init", "-q", "--bare", f"--template={GIT_TEMPLATE}", "-b", "main", str(self.up)], check=True
        )
        subprocess.run(
            ["git", "clone", "-q", f"--template={GIT_TEMPLATE}", str(self.up), str(self.dev)],
            check=True,
            capture_output=True,
        )
        self.g("checkout", "-q", "-b", "main")
        self.base = self.commit({"a.py": "1\n", "b.py": "2\n"}, "base", age=base_age_hours)
        self.g("push", "-q", "origin", "main")
        subprocess.run(
            ["git", "clone", "-q", f"--template={GIT_TEMPLATE}", str(self.up), str(self.repo)],
            check=True,
            capture_output=True,
        )
        self.prs, self.calls, self.lands, self.chains, self.next_batch = {}, [], [], [], 900
        shutil.rmtree(pc.WORK, ignore_errors=True)
        pc.WORK.mkdir(parents=True)
        shutil.rmtree(tmp / "wt", ignore_errors=True)  # PR_CHAIN_WT_ROOT: a worktree an earlier scenario left would be reused
        pc.__dict__.update(ORIG)
        pc.CFG.land_mode, pc.CFG.max_base_age_hours, pc.CFG.batch_branch_prefix = "batch", 48.0, "merge-flow/batch"
        pc.log = lambda m: None
        pc.CHECKOUT, pc.DRY, pc.sh = self.repo, False, self.sh
        pc.chain_label = lambda pr, want: None
        pc.cleanup_pr = lambda *a, **k: None
        pc.run_chain = lambda n, a, from_gate=False, approved=None, seed=None, **kw: (
            self.chains.append(dict(pr=n, seed=seed, approved=approved, from_gate=from_gate)), "CHAINED")[1]
        pc.land = self.land

    def g(self, *a, cwd=None, env=None):
        e = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
             "GIT_COMMITTER_EMAIL": "t@t", **(env or {})}
        return subprocess.run(["git", *a], cwd=cwd or self.dev, check=True, capture_output=True, text=True, env=e).stdout.strip()

    def commit(self, files, msg, age=0):
        for path, text in files.items():
            (self.dev / path).write_text(text)
        self.g("add", "-A")
        stamp = f"{int(time.time() - age * 3600)} +0000"
        self.g("commit", "-q", "-m", msg, env={"GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp})
        return self.g("rev-parse", "HEAD")

    def pr(self, n, files, ready=True):
        self.g("checkout", "-q", "-b", f"pr{n}", self.base)
        head = self.commit(files, f"feat: pr {n}")
        self.g("push", "-q", "origin", f"pr{n}", f"pr{n}:refs/pull/{n}/head")
        self.prs[n] = dict(number=n, state="OPEN", head=head, branch=f"pr{n}", checks="SUCCESS", base="main")
        if ready:
            self.ready(n)
        return head

    def ready(self, n):
        h = self.prs[n]["head"]
        pc.set_state(n, status="BATCH-READY", head=h, gate_head=h, reviewer="rev review, gate audit")
        self.park_batch_ready(n, h, self.prs[n]["branch"])

    def park_batch_ready(self, n, head, branch):
        """What a finished chain leaves for PR n: a real shared claim on its branch, a confirmed checkpoint whose saved
        state names `head` as the approved gate head, parked on status:BATCH-READY. A second ready takes the claim again."""
        authority = shared_authority.SharedAuthority.from_config(config.SHARED_CONFIG, self.repo)
        resource = shared_authority.ResourceIdentity(REPO, shared_authority.ResourceKind.PR, n)
        lifecycle = shared_authority.ClaimLifecycle
        old = authority.read(resource)
        if old is not None and old.record.lifecycle in (lifecycle.CLAIMED, lifecycle.WORKING):
            authority.release(resource, old.record.generation, old.record.run_id)
            old = None
        # a claim an earlier ready parked is taken again the way a batch takes its members back (_shared_batch_activate)
        again = {} if old is None else dict(expected_oid=old.oid, allow_released=old.record.lifecycle == lifecycle.RELEASED,
                                            wake_condition_satisfied=True)
        stamp = time.time_ns()
        initial = authority.acquire(resource, "seed-environment", f"seed-run-{n}-{stamp}", owned_branch_ref=f"refs/heads/{branch}", **again)
        checkpoint = shared_checkpoint.capture_checkpoint(
            self.repo, repository=REPO, resource=resource, generation=initial.record.generation,
            run_id=initial.record.run_id, stage="land", config_version=shared_steps.checkpoint_config_version(config.SHARED_CONFIG),
            workflow_state={"node": "land", "counts": {"rounds": 2}, "head": head,
                            "saved_state": {"status": "BATCH-READY", "head": head, "gate_head": head, "reviewed_head": head,
                                            "reviewer": "rev review, gate audit", "branch": branch, "base": "main"}},
            operation_id=f"fixture-batch-checkpoint-{n}-{stamp}")
        result = shared_checkpoint.publish_checkpoint(
            authority, resource, checkpoint, expected_checkpoint_oid=None,
            checkpoint_ref=shared_checkpoint.checkpoint_ref_for(resource, initial.record.generation, initial.record.run_id))
        assert result.status == "confirmed", result
        authority.park(resource, initial.record.generation, initial.record.run_id,
                       reason="ready for batch fixture", wake_condition="status:BATCH-READY", stage="land")

    def rest(self, n):
        """A PR that is no longer ready: its claim leaves BATCH-READY and is parked on status:RESTING (the same
        release-or-reacquire handling as park_batch_ready)."""
        authority = shared_authority.SharedAuthority.from_config(config.SHARED_CONFIG, self.repo)
        resource = shared_authority.ResourceIdentity(REPO, shared_authority.ResourceKind.PR, n)
        lifecycle = shared_authority.ClaimLifecycle
        old = authority.read(resource)
        if old is not None and old.record.lifecycle in (lifecycle.CLAIMED, lifecycle.WORKING):
            authority.release(resource, old.record.generation, old.record.run_id)
            old = None
        again = {} if old is None else dict(expected_oid=old.oid, allow_released=old.record.lifecycle == lifecycle.RELEASED,
                                            wake_condition_satisfied=True)
        snap = authority.acquire(resource, "seed-environment", f"rest-run-{n}-{time.time_ns()}",
                                 owned_branch_ref=f"refs/heads/{self.prs[n]['branch']}", **again)
        authority.park(resource, snap.record.generation, snap.record.run_id,
                       reason="rested", wake_condition="status:RESTING", stage="land")

    def push(self, n, files):
        self.g("checkout", "-q", f"pr{n}")
        head = self.commit(files, "fix: more")
        self.g("push", "-q", "origin", f"pr{n}", f"pr{n}:refs/pull/{n}/head")
        self.prs[n]["head"] = head
        return head

    def move_main(self, files, age=0):
        self.g("checkout", "-q", "main")
        sha = self.commit(files, "main moves", age=age)
        self.g("push", "-q", "origin", "main")
        self.g("fetch", "-q", "origin", cwd=self.repo)
        return sha

    def view(self, n):
        p = self.prs[n]
        rollup = p.get("rollup")
        if rollup is None:
            rollup = [{"name": c, "conclusion": "" if p["checks"] == "PENDING" else p["checks"],
                           "state": "PENDING" if p["checks"] == "PENDING" else "",
                           "detailsUrl": f"https://github.com/{REPO}/actions/runs/7{n}/job/1"} for c in REQUIRED]
        if p["checks"] == "MISSING":
            rollup = []
        return dict(number=n, state=p["state"], title=f"pr {n}", body=p.get("text", f"Fixes #{n}00"), isDraft=p.get("draft", False), headRefName=p["branch"],
                    headRefOid=p["head"], mergeStateStatus="BEHIND", author={"login": "owner"},
                    isCrossRepository=p.get("crossRepository", False), updatedAt=p.get("updatedAt"),
                    closingIssuesReferences=[{"number": n * 100}], files=[{"path": "x.py"}], baseRefName=p["base"],
                    statusCheckRollup=rollup, additions=1, deletions=0, labels=[dict(name=x) for x in p.get("labels", [])],
                    url=f"https://github.com/{REPO}/pull/{n}", reviewDecision=p.get("review", "APPROVED"))

    def sh(self, *c, **k):
        if c and str(c[0]).endswith("fold.py") or any(str(x).endswith("fold.py") for x in c):
            self.calls.append(("fold.py",))
            return ok_proc(rc=2)
        if c[:1] != ("gh",):
            return REAL_SH(*c, **k)
        a = c[1:]
        self.calls.append(a)
        if a[:2] == ("pr", "view"):
            return ok_proc(json.dumps(self.view(int(a[2]))))
        if a[:2] == ("pr", "list"):
            head = a[a.index("--head") + 1] if "--head" in a else None
            return ok_proc(json.dumps([self.view(n) for n, p in self.prs.items()
                                       if p["state"] == "OPEN" and head in (None, p["branch"])]))
        if a[:2] == ("issue", "list"):
            return ok_proc("[]")
        if a[:2] == ("issue", "view"):  # review() writes the linked issue's text (issues_text reads these fields)
            return ok_proc(json.dumps(dict(number=int(a[2]), state="OPEN", title=f"issue {a[2]}", body="")))
        if a[:1] == ("api",) and a[1].startswith(f"repos/{REPO}/rules/branches/"):
            return ok_proc("[]")
        if a[:1] == ("api",) and a[1].endswith("/protection"):
            return ok_proc("{}")
        if a[:2] == ("api", "graphql"):
            query = next((arg[6:] for arg in a if arg.startswith("query=")), "")
            if "branchProtectionRules" in query:
                return ok_proc(json.dumps({"data": {"repository": {"branchProtectionRules": {"nodes": []}}}}))
            if "reviewThreads" in query:
                raw_pr = next((arg[3:] for arg in a if arg.startswith("pr=")), "0")
                pr = int(raw_pr)
                return ok_proc(json.dumps({"data": {"repository": {"pullRequest": {"reviewThreads": {
                    "pageInfo": {"hasNextPage": False, "endCursor": None},
                    "nodes": self.prs.get(pr, {}).get("threads", []),
                }}}}}))
            return ok_proc("{}")
        if a[:2] == ("pr", "create"):
            opt = {a[i]: a[i + 1] for i in range(2, len(a) - 1) if a[i].startswith("--")}
            n, branch = self.next_batch, opt["--head"]
            self.next_batch += 1
            head = self.g("rev-parse", f"refs/heads/{branch}", cwd=self.up)
            self.prs[n] = dict(number=n, state="OPEN", head=head, branch=branch, checks="PENDING", base=opt["--base"],
                               body=opt["--body"], title=opt["--title"])
            return ok_proc(f"https://github.com/{REPO}/pull/{n}\n")
        if a[:2] == ("pr", "close"):
            n = int(a[2])
            self.prs[n]["state"] = "CLOSED"
            if "--delete-branch" in a:
                self.g("update-ref", "-d", f"refs/heads/{self.prs[n]['branch']}", cwd=self.up)
            return ok_proc()
        if a[:1] == ("api",) and "/git/ref/heads/" in a[1]:
            branch = a[1].split("/git/ref/heads/")[1]
            return ok_proc(next(p["head"] for p in self.prs.values() if p["branch"] == branch) + "\n")
        return ok_proc()

    def land(self, pr, head, reviewer, approve_only=False):
        self.lands.append((pr, head, reviewer))
        self.prs[pr]["state"] = "MERGED"
        self.g("update-ref", "refs/heads/main", head, cwd=self.up)  # a merge puts the window's history on main
        return "MERGED"

    def writes(self):
        return [c for c in self.calls if c[0] in ("pr", "label", "run") and c[1] in WRITES or c[:1] == ("api",) and "-X" in c]

    def batch(self):
        f = pc.WORK / "batch.json"
        return json.loads(f.read_text()) if f.exists() else None

    def remote_batches(self):
        return self.g("for-each-ref", "--format=%(refname:short)", "refs/heads/merge-flow", cwd=self.up).split()


def st(n):
    return json.loads((pc.WORK / "prs" / str(n) / "STATE.json").read_text())


def ledger_rows(stage):
    f = pc.WORK / "ledger.jsonl"
    return [r for r in map(json.loads, f.read_text().splitlines() if f.exists() else []) if r.get("stage") == stage]


def closes(w, number=900):
    """The reason each close of batch PR `number` posted: batch_close runs `gh pr close`, then `gh pr comment --body`."""
    return [c[c.index("--body") + 1] for c in w.writes() if c[:2] == ("pr", "comment") and c[2] == str(number)]


def guard(w, numbers):
    """The publisher a batch run leaves in place while it lands: land() and the landing helper take the claims they
    guard from it (shared_landing.worker_context), so a test that lands by hand must install one over real claims."""
    authority = shared_authority.SharedAuthority.from_config(config.SHARED_CONFIG, w.repo)
    members = [authority.read(shared_authority.ResourceIdentity(REPO, shared_authority.ResourceKind.PR, n)) for n in numbers]
    return shared_batch.BatchPublisher(authority, members, branch_prefix=pc.CFG.batch_branch_prefix)


def claim_context(w, number, head, batch=False):
    """The PR_CHAIN_LANDING_OWNERS text land() passes the landing helper (shared_landing.worker_context), for a live claim
    on PR `number` taken now, so a helper run by hand has the owner that a land run has."""
    authority = shared_authority.SharedAuthority.from_config(config.SHARED_CONFIG, w.repo)
    resource = shared_authority.ResourceIdentity(REPO, shared_authority.ResourceKind.PR, number)
    snap = authority.acquire(resource, "seed-environment", f"land-run-{number}-{time.time_ns()}")
    return json.dumps({"repo": REPO, "pr": number, "head": head, "batch": batch,
                       "claims": [{"number": number, "generation": snap.record.generation, "run_id": snap.record.run_id}]})


ARGS = types.SimpleNamespace(land=True, review_model="rev", gate_model="gate", addendum_model="gate", escalate_model="gate", ui_model="ui", fix_model="fix", no_post=True)


@contextlib.contextmanager
def section(name):
    """Keep each scenario independent and release its scratch repositories promptly."""
    first_world = World.count
    try:
        yield
        if name in KNOWN_GAPS:
            gaps.append(name)
            print(f"FAIL {name}: runs to its end now; take it out of KNOWN_GAPS (#464)"); fails.append(name)
    except Exception as e:  # noqa: BLE001
        if name in KNOWN_GAPS:
            gaps.append(name)
            print(f"gap  {name} (#464): {type(e).__name__}: {str(e)[:200]}")
        else:
            print(f"FAIL {name}: {type(e).__name__}: {str(e)[:300]}")
            fails.append(name)
    finally:
        for number in range(first_world + 1, World.count + 1):
            shutil.rmtree(tmp / f"world{number}", ignore_errors=True)


# ---------------------------------------------------------------- config
with section("config"):
    def cfg(data):
        c = config.Cfg()
        c.load(data, env={}, near=config.UNSET, fallback=config.UNSET, folder=config.UNSET)
        return c
    d = cfg({})
    check("config: defaults", (d.land_mode, d.max_base_age_hours, d.batch_branch_prefix), ("pr", 48.0, "merge-flow/batch"))
    s = cfg({"land": {"mode": "batch", "max_base_age_hours": 6, "batch_branch_prefix": "x/y"}})
    check("config: [land] values", (s.land_mode, s.max_base_age_hours, s.batch_branch_prefix), ("batch", 6.0, "x/y"))
    import logging
    seen = []
    h = logging.Handler(); h.emit = lambda r: seen.append((r.levelname, r.getMessage())); logging.getLogger().addHandler(h)
    check("config: an unknown mode reads as pr", cfg({"land": {"mode": "bacth"}}).land_mode, "pr")
    check("config: an unknown mode logs a warning", [lv for lv, m in seen if "bacth" in m], ["WARNING"])
    logging.getLogger().removeHandler(h)

# ---------------------------------------------------------------- needs_main, fold, review
with section("behind but clean"):
    w = World(); head = w.pr(1, {"f1.py": "1\n"}); main = w.move_main({"m.py": "m\n"})
    hooks = (w.up / "hooks", w.dev / ".git" / "hooks", w.repo / ".git" / "hooks")
    check("World repositories omit copied Git hook templates", [p.name for d in hooks for p in d.glob("*")], [])
    check("needs_main: batch, behind and clean -> False", pc.needs_main(head, main), False)
    check("fold: batch leaves a behind-but-clean PR unfolded", (pc.fold(1, pc.pr_info(1)), [c for c in w.calls if c == ("fold.py",)]), (head, []))
    pc.DRY = True
    verdict, _, rhead = pc.review(1, 1, "review", "rev", False)
    check("review: batch reviews a behind-but-clean head as it is", (verdict != "BEHIND", rhead), (True, head))
    pc.DRY, pc.CFG.land_mode = False, "pr"
    check("needs_main: pr mode, behind -> True", pc.needs_main(head, main), True)
    check("review: pr mode says BEHIND", pc.review(1, 2, "review", "rev", False)[0], "BEHIND")
    pc.heal_train = lambda train: None
    pc.fold(1, pc.pr_info(1))
    check("fold: pr mode folds as today", [c for c in w.calls if c == ("fold.py",)], [("fold.py",)])

with section("head contains main"):
    w = World(); head = w.pr(1, {"f1.py": "1\n"}); w.g("fetch", "-q", "origin", cwd=w.repo)
    check("needs_main: head holds main -> False in batch mode", pc.needs_main(head, w.base), False)
    pc.CFG.land_mode = "pr"
    check("needs_main: head holds main -> False in pr mode", pc.needs_main(head, w.base), False)

with section("conflict folds"):
    w = World(); head = w.pr(1, {"a.py": "pr\n"}); main = w.move_main({"a.py": "main\n"})
    pc.heal_train = lambda train: None
    check("needs_main: batch, conflict -> True", pc.needs_main(head, main), True)
    check("fold: a behind PR that conflicts folds (conflict -> None)", (pc.fold(1, pc.pr_info(1)), [c for c in w.calls if c == ("fold.py",)]), (None, [("fold.py",)]))
    check("review: batch says BEHIND on a conflict", pc.review(1, 1, "review", "rev", False)[0], "BEHIND")

with section("old base folds"):
    w = World(base_age_hours=72); head = w.pr(1, {"f1.py": "1\n"}); main = w.move_main({"m.py": "m\n"})
    pc.heal_train = lambda train: None
    check("needs_main: batch, base older than the limit -> True", pc.needs_main(head, main), True)
    pc.fold(1, pc.pr_info(1))
    check("fold: an old base folds", [c for c in w.calls if c == ("fold.py",)], [("fold.py",)])
    pc.CFG.max_base_age_hours = 100.0
    check("needs_main: batch, base inside a longer limit -> False", pc.needs_main(head, main), False)

# ---------------------------------------------------------------- the chain ends BATCH-READY
for engine in ("flow",):
    with section(f"chain end ({engine})"):
        w = World()
        pc.__dict__.update(ORIG); pc.log = lambda m: None
        pc.CFG.land_mode, pc.DRY = "batch", False
        pc.sh = lambda *c, **k: ok_proc()
        pc.review_thread_gate = lambda *a, **k: {"state": "clear"}
        info = dict(number=1, state="OPEN", files=[{"path": "x.py"}], author={"login": "owner"}, isCrossRepository=False,
                    headRefName="pr", title="t", body="")
        pc.pr_info = lambda n: info
        pc.branch_head = lambda i: "h0"; pc.fetch = lambda i: "m"; pc.release = lambda n: None
        pc.fold = lambda n, i: "h0"
        pc.chain_label = lambda pr, want: None; pc.cleanup_pr = lambda *a, **k: None
        def review(pr, rnd, kind, model, post, old=None, extra="", **kw):
            vp = tmp / f"v-{engine}-{kind}.md"; vp.write_text("PASS\nhead h0\n"); return "PASS", vp, "h0"
        pc.review = review
        pc.ci_red = lambda pr, head: []; pc.gate_findings = lambda pr: []; pc.ci_pending = lambda pr, head: False
        pc.wait_ci = lambda pr, head, minutes=45: "GREEN"
        landed = []
        pc.land = lambda pr, head, reviewer, approve_only=False: (landed.append((pr, head, approve_only)), "APPROVED" if approve_only else "MERGED")[1]
        a = types.SimpleNamespace(max_rounds=4, max_audits=2, vision_ok=False, no_gate=False, no_post=True, no_human=False, land=True,
                                  max_ui=3, review_model="rev", gate_model="gate", addendum_model="gate", escalate_model="gate", ui_model="ui", fix_model="fix")
        got = pc.run_chain(1, a)
        check(f"chain ({engine}): ends BATCH-READY", got, "BATCH-READY")
        check(f"chain ({engine}): one approve-only land call", landed, [(1, "h0", True)])
        pc.land = lambda pr, head, reviewer, approve_only=False: "LAND-FAILED: STOP: required checks not green: {'ci/tests': 'FAILURE'}"
        check(f"chain ({engine}): a refused approval is not BATCH-READY", pc.run_chain(1, a), "CI-RED")
        pc.CFG.land_mode = "pr"; landed.clear()
        pc.land = lambda pr, head, reviewer, approve_only=False: (landed.append((pr, head, approve_only)), "MERGED")[1]
        check(f"chain ({engine}): pr mode still merges", (pc.run_chain(1, a), landed), ("MERGED", [(1, "h0", False)]))

with section("land() approve-only"):
    w = World(); w.pr(1, {"f1.py": "1\n"})
    pc.land = ORIG["land"]
    pc.SHARED_BATCH_PUBLISHER = guard(w, [1])
    ran = []
    pc.pr_info = lambda n: dict(author={"login": "owner"})
    pc.sh = lambda *c, **k: (ran.append(c), ok_proc("approved as bot\n"))[1]
    check("land(approve_only): returns APPROVED", pc.land(1, "h" * 40, "r", approve_only=True), "APPROVED")
    check("land(approve_only): passes the flag and touches no git", (len(ran), ran[0][-1]), (1, "--approve-only"))

with section("pick"):
    w = World(); h = w.pr(1, {"f1.py": "1\n"})
    for head in (h, "0" * 40):
        why = pc.owner_reason(dict(number=1, headRefOid=head, author={"login": "owner"}), "")
        check(f"pick: BATCH-READY is never free ({'same' if head == h else 'new'} head)", bool(why and "batch" in why), True)
    check("BATCH-READY is resume's", "BATCH-READY" in pc.RESUME_OWNED, True)
    check("RECOVERY-RETRY is resume's", "RECOVERY-RETRY" in pc.RESUME_OWNED, True)
    end = pc.FLOW["end_states"].get("BATCH-READY") or {}
    check("flow.json: BATCH-READY is a waiting state, not retryable", (end.get("group"), bool(end.get("retryable"))), ("waiting", False))

# ---------------------------------------------------------------- the batch step
with section("open and land"):
    w = World()
    h1, h2 = w.pr(1, {"f1.py": "1\n"}), w.pr(2, {"f2.py": "2\n"})
    main = w.move_main({"m.py": "m\n"})
    rows = pc.batch_step(ARGS)
    b = w.batch()
    check("open: one batch PR", [c[:2] for c in w.writes()], [("pr", "create")])
    check("open: batch.json keys", sorted(b), sorted(["pr", "url", "branch", "base", "commit", "heads", "opened", "queue", "held"]))
    check("open: batch.json values", (b["pr"], b["url"], b["base"], b["heads"], b["queue"], b["held"]),
          (900, f"https://github.com/{REPO}/pull/900", main, {"1": h1, "2": h2}, [], []))
    check("open: branch name", bool(re.fullmatch(r"merge-flow/batch-\d{8}-\d{6}", b["branch"])), True)
    check("open: opened stamp", bool(re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", b["opened"])), True)
    check("open: the pushed branch is the commit", w.g("rev-parse", b["branch"], cwd=w.up), b["commit"])
    check("open: the body is merge-flow's", merge_flow.parse_window_body(w.prs[900]["body"]), (main, {1: h1, 2: h2}))
    check("open: the body links the issues", ("Refs #100" in w.prs[900]["body"], "Refs #200" in w.prs[900]["body"]), (True, True))
    check("open: each PR knows its batch", (st(1).get("batch"), st(2).get("batch")), (900, 900))
    row = ledger_rows("batch-open")
    check("open: ledger row uses batch= and prs=", [(r.get("batch"), r.get("prs"), "pr" in r) for r in row], [(900, [1, 2], False)])
    check("open: batch-plan logged", [(r.get("batch"), "pr" in r) for r in ledger_rows("batch-plan")], [(None, False)])

    w.calls.clear(); pc.batch_step(ARGS)
    check("pending: waits", (w.writes(), w.lands, w.batch()["pr"]), ([], [], 900))
    w.prs[900]["checks"] = "SUCCESS"
    rows = pc.batch_step(ARGS)
    check("green: lands the batch PR at its commit", [(p, h) for p, h, _ in w.lands], [(900, b["commit"])])
    check("green: both PRs end MERGED", (st(1)["status"], st(2)["status"]), ("MERGED", "MERGED"))
    check("green: the why names the batch", st(1)["why"], "landed in merge-flow batch #900")
    check("green: rows", sorted(rows), [(1, "MERGED"), (2, "MERGED")])
    check("green: cleared", (w.batch(), st(1).get("batch")), ({"pr": None, "queue": [], "held": []}, None))
    check("green: ledger batch-land", [(r["batch"], r["prs"]) for r in ledger_rows("batch-land")], [(900, [1, 2])])

with section("release PR batch hold"):
    def add_release(w, *, updated_at, cross_repository=False):
        w.prs[777] = {
            "number": 777,
            "state": "OPEN",
            "head": "f" * 40,
            "branch": "release/v0.35.0",
            "checks": "PENDING",
            "base": "main",
            "updatedAt": updated_at,
            "crossRepository": cross_repository,
        }

    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    w = World()
    w.pr(1, {"f1.py": "1\n"})
    pc.batch_step(ARGS)
    w.prs[900]["checks"] = "SUCCESS"
    add_release(w, updated_at=now)
    w.calls.clear()
    pc.batch_step(ARGS)
    release_comments = [c[c.index("--body") + 1] for c in w.calls if c[:2] == ("pr", "comment") and c[2] == "900"]
    check("recent same-repo release holds the batch and explains why",
          (w.prs[900]["state"], w.lands, len(release_comments), "#777" in release_comments[0] if release_comments else False),
          ("OPEN", [], 1, True))
    w.calls.clear()
    pc.batch_step(ARGS)
    check("same release does not post the hold comment every lap",
          len([c for c in w.calls if c[:2] == ("pr", "comment") and c[2] == "900"]), 0)

    for terminal in ("MERGED", "CLOSED"):
        w = World()
        w.pr(1, {"f1.py": "1\n"})
        pc.batch_step(ARGS)
        w.prs[900]["checks"] = "SUCCESS"
        add_release(w, updated_at=now)
        pc.batch_step(ARGS)
        w.prs[777]["state"] = terminal
        pc.batch_step(ARGS)
        check(f"release {terminal.lower()} resumes the batch", (w.prs[900]["state"], len(w.lands)), ("MERGED", 1))

    old = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 25 * 60 * 60))
    w = World()
    w.pr(1, {"f1.py": "1\n"})
    pc.batch_step(ARGS)
    w.prs[900]["checks"] = "SUCCESS"
    add_release(w, updated_at=old)
    pc.batch_step(ARGS)
    check("release hold expires after 24 hours without an update", (w.prs[900]["state"], len(w.lands)), ("MERGED", 1))

    w = World()
    w.pr(1, {"f1.py": "1\n"})
    pc.batch_step(ARGS)
    w.prs[900]["checks"] = "SUCCESS"
    add_release(w, updated_at=now, cross_repository=True)
    pc.batch_step(ARGS)
    check("release branch from a fork does not hold the batch", (w.prs[900]["state"], len(w.lands)), ("MERGED", 1))

with section("merged elsewhere"):
    w = World(); w.pr(1, {"f1.py": "1\n"}); w.pr(2, {"f2.py": "2\n"})
    pc.batch_step(ARGS)
    w.g("update-ref", "refs/heads/main", w.batch()["commit"], cwd=w.up)  # merged by hand: the window is on main
    for n in (1, 2, 900):
        w.prs[n]["state"] = "MERGED"
    pc.batch_step(ARGS)
    check("batch merged between laps: PRs end MERGED", (st(1)["why"], st(2)["status"], w.batch()["pr"], w.lands),
          ("landed in merge-flow batch #900", "MERGED", None, []))

with section("merged batch, a head not on main"):
    w = World(); h1 = w.pr(1, {"f1.py": "1\n"}); w.pr(2, {"f2.py": "2\n"})
    pc.batch_step(ARGS)
    w.g("push", "-q", "origin", f"{h1}:refs/heads/main")  # main got #1's approved head, not #2's
    w.prs[900]["state"] = "MERGED"
    pc.batch_step(ARGS)
    check("merged batch: #1 ends MERGED", (st(1)["status"], st(1)["why"]), ("MERGED", "landed in merge-flow batch #900"))
    check("merged batch: #2 stays BATCH-READY with no batch", (st(2)["status"], st(2).get("batch")), ("BATCH-READY", None))
    check("merged batch: a batch-land row marks #2 missing",
          [(r["batch"], r["prs"]) for r in ledger_rows("batch-land") if r.get("missing")], [(900, [2])])

with section("batch branch: dropped when it merges"):
    w = World(); w.pr(1, {"f1.py": "1\n"}); w.pr(2, {"f2.py": "2\n"})
    pc.batch_step(ARGS); w.prs[900]["checks"] = "SUCCESS"
    check("merged branch: on the remote before the batch lands", w.remote_batches(), [w.batch()["branch"]])
    pc.batch_step(ARGS)
    check("merged branch: the batch PR is MERGED", w.prs[900]["state"], "MERGED")
    check("merged branch: the batch branch is gone from the remote", w.remote_batches(), [])

with section("batch branch: dropped when closed by hand"):
    w = World(); w.pr(1, {"f1.py": "1\n"})
    pc.batch_step(ARGS)
    check("hand-closed branch: on the remote before the close", w.remote_batches(), [w.batch()["branch"]])
    w.prs[900]["state"] = "CLOSED"  # closed by hand: nothing deletes the branch but the chain
    pc.batch_step(ARGS)
    check("hand-closed branch: the batch branch is gone from the remote", w.remote_batches(), [])

with section("land refused"):
    for msg, closed in (("LAND-FAILED: STOP: #900 is BEHIND", True),
                        ("LAND-FAILED: GraphQL: the head branch is not up to date with the base branch", True), ("LAND-FAILED: STOP: approval refused", False)):
        w = World()
        w.pr(1, {"f1.py": "1\n"})
        pc.batch_step(ARGS); w.prs[900]["checks"] = "SUCCESS"
        pc.land = lambda pr, head, reviewer, approve_only=False, m=msg: m
        pc.batch_step(ARGS)
        check(f"refused ({msg[-14:]}): {'closed' if closed else 'left open'}", (w.prs[900]["state"], w.batch()["pr"], st(1)["status"]),
              ("CLOSED", None, "BATCH-READY") if closed else ("OPEN", 900, "BATCH-READY"))

with section("verify refuses"):
    w = World(); w.pr(1, {"f1.py": "1\n"})
    pc.batch_step(ARGS); w.prs[900]["checks"] = "SUCCESS"
    real_verify = merge_flow.verify
    merge_flow.verify = lambda *a: ["not the approved heads"]
    pc.batch_step(ARGS)
    merge_flow.verify = real_verify
    check("verify problems: nothing lands", (w.lands, st(1)["status"]), ([], "BATCH-READY"))
    closed = closes(w)
    check("verify problems: the batch closes with the problems as the reason, one strike",
          (w.prs[900]["state"], w.batch()["pr"], ["not the approved heads" in r and "\n" not in r for r in closed],
           list((st(1).get("batch_strikes") or {}).values())), ("CLOSED", None, [True], [1]))

with section("red of two splits"):
    w = World(); h1, h2 = w.pr(1, {"f1.py": "1\n"}), w.pr(2, {"f2.py": "2\n"})
    pc.batch_step(ARGS); w.prs[900]["checks"] = "FAILURE"
    pc.batch_step(ARGS)
    check("red 2: closed", (w.prs[900]["state"], w.remote_batches()), ("CLOSED", []))
    check("red 2: two queue groups", (w.batch()["pr"], w.batch()["queue"]), (None, [[1], [2]]))
    check("red 2: no chain runs", w.chains, [])
    check("red 2: ledger batch-split", [(r["batch"], r["prs"]) for r in ledger_rows("batch-split")], [(900, [1, 2])])
    pc.batch_step(ARGS)
    check("red 2: the next batch holds the first group only", (w.batch()["heads"], w.batch()["queue"]), ({"1": h1}, [[2]]))

with section("red of one"):
    w = World(); h1 = w.pr(1, {"f1.py": "1\n"})
    pc.batch_step(ARGS); w.prs[900]["checks"] = "FAILURE"
    pc.batch_step(ARGS)
    check("red 1: closed, chain runs once", (w.prs[900]["state"], [c["pr"] for c in w.chains]), ("CLOSED", [1]))
    seed = w.chains[0]["seed"]
    text = seed.read_text()
    check("red 1: seed name", bool(re.fullmatch(r"batch-red-\d+\.md", seed.name)) and seed.parent == pc.WORK / "prs" / "1", True)
    check("red 1: seed head", text.splitlines()[:3], ["FAIL", f"head {h1}", "Findings:"])
    check("red 1: seed finding", (text.splitlines()[3].startswith("- P1 batch-ci:0 - "), REQUIRED[0] in text, "/actions/runs/7900/" in text, "merge" in text),
          (True, True, True, True))
    check("red 1: no new batch in the same lap", (w.batch()["pr"], len([c for c in w.writes() if c[:2] == ("pr", "create")])), (None, 1))

with section("main moved"):
    w = World(); w.pr(1, {"f1.py": "1\n"})
    pc.batch_step(ARGS)
    branch = w.batch()["branch"]
    main = w.move_main({"m.py": "m\n"})
    pc.batch_step(ARGS)
    # the batch branch is deleted in a second, guarded step that may leave it for a later lap, so it is not checked here
    check("main moved: the batch PR is closed with a reason", (w.prs[900]["state"], ["main moved" in r for r in closes(w)]), ("CLOSED", [True]))
    check("main moved: planned again on the new main", (w.batch()["pr"], w.batch()["base"]), (901, main))
    check("main moved: ledger batch-close", [r["batch"] for r in ledger_rows("batch-close")], [900])
    check("main moved: the PR was not folded or rerun", w.chains, [])

with section("pushed head"):
    w = World(); w.pr(1, {"f1.py": "1\n"}); h2 = w.pr(2, {"f2.py": "2\n"})
    pc.batch_step(ARGS)
    w.push(1, {"f1.py": "new\n"})
    pc.batch_step(ARGS)
    check("pushed head: batch closed", w.prs[900]["state"], "CLOSED")
    check("pushed head: that PR's chain runs from the top", [(c["pr"], c["seed"], c["approved"], c["from_gate"]) for c in w.chains],
          [(1, None, None, False)])
    check("pushed head: the others go in a new batch", w.batch()["heads"], {"2": h2})

with section("left the batch"):
    w = World(); w.pr(1, {"f1.py": "1\n"}); w.pr(2, {"f2.py": "2\n"})
    pc.batch_step(ARGS)
    w.rest(1)  # its claim leaves BATCH-READY, as a PR that is no longer ready is parked; the local STATE follows
    pc.set_state(1, status="RESTING")
    pc.batch_step(ARGS)
    check("a PR no longer BATCH-READY closes the batch", (w.prs[900]["state"], list(w.batch()["heads"]), st(1).get("batch")), ("CLOSED", ["2"], None))

with section("remote claim left BATCH-READY with a stale local cache"):
    w = World()
    w.pr(1, {"f1.py": "1\n"})
    h2 = w.pr(2, {"f2.py": "2\n"})
    pc.batch_step(ARGS)
    w.rest(1)
    w.prs[900]["checks"] = "SUCCESS"
    pc.batch_step(ARGS)
    authority = shared_authority.SharedAuthority.from_config(config.SHARED_CONFIG, w.repo)
    resource = shared_authority.ResourceIdentity(REPO, shared_authority.ResourceKind.PR, 1)
    claim = authority.read(resource)
    batch = w.batch() or {}
    check("a RESTING shared claim is not landed from stale local BATCH-READY state",
          (w.prs[900]["state"], w.lands, claim.record.wake_condition, st(1)["status"], batch.get("heads")),
          ("CLOSED", [], "status:RESTING", "RESTING", {"2": h2}))

with section("a closed PR ends CLOSED and closes the batch"):
    w = World(); w.pr(1, {"f1.py": "1\n"}, ready=False); w.pr(2, {"f2.py": "2\n"})  # the batch is PR 2 alone, as after a leave
    pc.batch_step(ARGS)
    w.prs[2]["state"] = "CLOSED"
    pc.batch_step(ARGS)
    check("a closed PR ends CLOSED and closes the batch", (st(2)["status"], w.prs[900]["state"], w.batch()["pr"]), ("CLOSED", "CLOSED", None))

with section("member retargeted off main"):
    w = World(); w.pr(1, {"f1.py": "1\n"}); h2 = w.pr(2, {"f2.py": "2\n"})
    pc.batch_step(ARGS)
    w.prs[900]["checks"] = "SUCCESS"
    w.prs[1]["base"] = "release"  # the same head, now aimed at another base
    pc.batch_step(ARGS)
    reasons = closes(w)
    check("retarget: nothing lands", w.lands, [])
    check("retarget: the batch PR closes with a one-line reason that names #1",
          (w.prs[900]["state"], [("\n" not in r, "#1" in r) for r in reasons]), ("CLOSED", [(True, True)]))
    check("retarget: ledger batch-close", [r["batch"] for r in ledger_rows("batch-close")], [900])
    check("retarget: #1 leaves the batch; #2 goes in the next one and #1 stays held",
          (st(1).get("batch"), w.batch().get("pr"), w.batch().get("heads"), w.batch().get("held")), (None, 901, {"2": h2}, [1]))

with section("batch PR retargeted off main"):
    w = World(); h1, h2 = w.pr(1, {"f1.py": "1\n"}), w.pr(2, {"f2.py": "2\n"})
    pc.batch_step(ARGS)
    w.prs[900]["checks"] = "SUCCESS"
    w.prs[900]["base"] = "release"  # the batch PR itself is aimed at another base; its checks are green
    pc.batch_step(ARGS)
    reasons = closes(w)
    check("batch retarget: nothing lands", w.lands, [])
    check("batch retarget: the batch PR closes with a one-line reason that names the retarget",
          (w.prs[900]["state"], reasons), ("CLOSED", [f"Closed: the batch PR was retargeted off {pc.CFG.branch}; planning again."]))
    check("batch retarget: ledger batch-close", [r["batch"] for r in ledger_rows("batch-close")], [900])
    check("batch retarget: both members stay BATCH-READY", (st(1)["status"], st(2)["status"]), ("BATCH-READY", "BATCH-READY"))
    check("batch retarget: the members are planned again", (w.batch().get("pr"), w.batch().get("heads")), (901, {"1": h1, "2": h2}))

with section("changes requested in an open batch"):
    w = World(); w.pr(1, {"f1.py": "1\n"}); h2 = w.pr(2, {"f2.py": "2\n"})
    pc.batch_step(ARGS)
    w.prs[900]["checks"] = "SUCCESS"
    w.prs[1]["review"] = "CHANGES_REQUESTED"
    pc.batch_step(ARGS)
    reasons = closes(w)
    check("changes requested: nothing lands", w.lands, [])
    check("changes requested: the batch PR closes with a one-line reason that names #1",
          (w.prs[900]["state"], [("\n" not in r, "#1" in r) for r in reasons]), ("CLOSED", [(True, True)]))
    check("changes requested: #1 ends NEEDS-PERSON with the reason", (st(1)["status"], st(1).get("why", "")),
          ("NEEDS-PERSON", "approval withdrawn after BATCH-READY: changes requested; a person decides"))
    check("changes requested: #2 is planned again alone", (w.batch().get("pr"), w.batch().get("heads")), (901, {"2": h2}))

with section("draft in an open batch"):
    w = World(); w.pr(1, {"f1.py": "1\n"}); h2 = w.pr(2, {"f2.py": "2\n"})
    pc.batch_step(ARGS)
    w.prs[900]["checks"] = "SUCCESS"
    w.prs[1]["draft"] = True
    pc.batch_step(ARGS)
    check("draft: nothing lands", w.lands, [])
    check("draft: the batch PR closes, #1 ends NEEDS-PERSON, #2 is planned again",
          (w.prs[900]["state"], st(1)["status"], w.batch().get("pr"), w.batch().get("heads")), ("CLOSED", "NEEDS-PERSON", 901, {"2": h2}))

with section("approval dismissed, no batch"):
    w = World(); w.pr(1, {"f1.py": "1\n"}); h2 = w.pr(2, {"f2.py": "2\n"})
    w.prs[1]["review"] = "REVIEW_REQUIRED"
    pc.batch_step(ARGS)
    check("approval dismissed: #1 is not planned, #2 is", (w.batch().get("heads"), st(1)["status"]), ({"2": h2}, "NEEDS-PERSON"))
    check("approval dismissed: #1's reason says so", "approval dismissed" in st(1).get("why", ""), True)

with section("no review required"):
    w = World(); w.pr(1, {"f1.py": "1\n"}); w.pr(2, {"f2.py": "2\n"})
    w.prs[1]["review"] = w.prs[2]["review"] = ""
    pc.batch_step(ARGS)
    w.prs[900]["checks"] = "SUCCESS"
    pc.batch_step(ARGS)
    check("no review required: the batch lands and both PRs end MERGED",
          ([p for p, _, _ in w.lands], st(1)["status"], st(2)["status"]), ([900], "MERGED", "MERGED"))

with section("issue 734: member review threads go to the fixer before batch approval"):
    w = World()
    head = w.pr(1, {"f1.py": "1\n"})
    landed, fixed_head = [], "f" * 40
    pc.land = lambda *args, **kwargs: (landed.append(args), "APPROVED")[1]
    pc.review_thread_gate = lambda *args, **kwargs: {"state": "changed", "head": fixed_head}
    ctx = types.SimpleNamespace(
        pc=pc, pr=1, head=head, reviewer="reviewer", counts={"land_laps": 1}, approved=None,
        a=types.SimpleNamespace(land=True, fix_model="fix"),
    )
    chain_steps = importlib.import_module("chain_steps")
    outcome = chain_steps.land(ctx, {})
    check("issue 734: a thread fix restarts review before approval",
          (outcome, landed, ctx.head), ("threads_changed", [], fixed_head))

with section("issue 734: bot comment arrives on a green open batch"):
    w = World()
    w.pr(1, {"f1.py": "1\n"})
    h2 = w.pr(2, {"f2.py": "2\n"})
    pc.batch_step(ARGS)
    w.prs[900]["checks"] = "SUCCESS"
    thread = {"id": "PRRT_bot", "path": "f1.py", "line": 1, "originalLine": 1, "isResolved": False,
              "comments": {"nodes": [{"body": "Fix the unsafe branch.",
                                         "author": {"login": "scanner[bot]", "__typename": "Bot"}}]}}
    pc.conversation_resolution_required = lambda branch: True
    pc.review_threads = lambda pr: [thread] if pr == 900 else []
    replies, resolved, fixed = [], [], []

    def fix_member(pr, rnd, model, verdict, head, last_head, **kwargs):
        fixed.append(pr)
        new_head = w.push(pr, {"f1.py": "fixed\n"})
        report = pc.WORK / "prs" / str(pr) / f"r{rnd}-fix" / "fix-report.md"
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text("Fixed the unsafe branch.\nReview thread reply 1: Fixed in this commit.\nFIXED\n")
        return new_head, "pushed"

    pc.fix = fix_member

    def reply_review_thread(pr, thread_id, body):  # GitHub shows the reply in the thread, under the account that wrote it
        replies.append((pr, thread_id, body))
        thread["comments"]["nodes"].append({"id": "own", "body": body, "viewerDidAuthor": True,
                                            "author": {"login": "maintainer", "__typename": "User"}})
        return "own"

    pc.reply_review_thread = reply_review_thread
    pc.resolve_review_thread = lambda pr, thread_id, **_kwargs: resolved.append((pr, thread_id))
    pc.batch_step(ARGS)
    check("issue 734: comment file and line identify member #1",
          (fixed, replies[0][:2] if replies else None, resolved), ([1], (900, "PRRT_bot"), [(900, "PRRT_bot")]))
    check("issue 734: only the owner leaves; the other member is planned again",
          (w.lands, w.batch().get("heads"), st(1).get("batch_strikes"), st(2).get("batch_strikes"), w.chains),
          ([], {"2": h2}, None, None, [{"pr": 1, "seed": None, "approved": None, "from_gate": False}]))

with section("issue 734: a person-authored batch thread stays unresolved"):
    w = World()
    w.pr(1, {"f1.py": "1\n"})
    h2 = w.pr(2, {"f2.py": "2\n"})
    pc.batch_step(ARGS)
    w.prs[900]["checks"] = "SUCCESS"
    thread = {"id": "PRRT_person", "path": "f1.py", "line": 1, "originalLine": 1, "isResolved": False,
              "comments": {"nodes": [{"body": "Please explain this change.",
                                         "author": {"login": "reviewer", "__typename": "User"}}]}}
    pc.conversation_resolution_required = lambda branch: True
    pc.review_threads = lambda pr: [thread] if pr == 900 else []
    replies, resolved = [], []

    def answer_member(pr, rnd, model, verdict, head, last_head, **kwargs):
        report = pc.WORK / "prs" / str(pr) / f"r{rnd}-fix" / "fix-report.md"
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text("No code change was needed.\nReview thread reply 1: The existing check already covers this case.\nFIXED\n")
        return None, "fixer made no commit"

    pc.fix = answer_member
    def reply_to_person(pr, thread_id, body):
        replies.append((pr, thread_id, body))
        thread["comments"]["nodes"].append({
            "id": "chain-reply", "body": body, "viewerDidAuthor": True,
            "author": {"login": "maintainer", "__typename": "User"},
        })
        return "chain-reply"

    pc.reply_review_thread = reply_to_person
    pc.resolve_review_thread = lambda pr, thread_id, **_kwargs: resolved.append((pr, thread_id))
    pc.batch_step(ARGS)
    reasons = closes(w)
    check("issue 734: a human comment gets a reply but is never resolved",
          (replies[0][:2] if replies else None, resolved), ((900, "PRRT_person"), []))
    check("issue 734: an unresolved human comment names its owner and stays out of the batch",
          (w.lands, st(1)["status"], st(2).get("batch_strikes"), w.batch().get("heads"),
           any("#1" in reason and "f1.py:1" in reason and "@reviewer" in reason for reason in reasons)),
          ([], "NEEDS-PERSON", None, {"2": h2}, True))

with section("issue 734: merge refusal identifies an unresolved thread"):
    w = World()
    head = w.pr(1, {"f1.py": "1\n"})
    thread = {"id": "PRRT_refusal", "path": "f1.py", "line": 1, "originalLine": 1, "isResolved": False,
              "comments": {"nodes": [{"body": "Review this line.",
                                         "author": {"login": "scanner[bot]", "__typename": "Bot"}}]}}
    pc.conversation_resolution_required = lambda branch: True
    pc.review_threads = lambda pr: [thread] if pr == 1 else []
    pc.land = ORIG["land"]
    refusal = pc.land(1, head, "reviewer")
    check("issue 734: refusal names the PR, path, line, and author",
          all(value in refusal for value in ("PR #1", "f1.py:1", "@scanner[bot]")), True)

with section("issue 734: only an active matching branch rule enables thread handling"):
    w = World()
    saved_sh = pc.sh

    def branch_rules(*args, **kwargs):
        active = [{"type": "pull_request", "parameters": {"required_review_thread_resolution": True}}]
        if args[2].endswith("/protection"):
            return ok_proc("{}")
        return ok_proc(json.dumps(active if args[2].endswith("/branches/main") else []))

    pc.sh = branch_rules
    check("issue 734: required conversation resolution is read from active branch rules",
          (pc.conversation_resolution_required("main"), pc.conversation_resolution_required("release/next")),
          (True, False))
    pc.sh = saved_sh

with section("issue 734: retry after a thread reply does not duplicate it"):
    w = World()
    w.pr(1, {"f1.py": "1\n"})
    thread = {"id": "PRRT_retry", "path": "f1.py", "line": 1, "originalLine": 1, "isResolved": False,
              "comments": {"nodes": [{"body": "Please fix this line.",
                                         "author": {"login": "scanner[bot]", "__typename": "Bot"}}]}}
    pc.conversation_resolution_required = lambda branch: True
    pc.review_threads = lambda pr: [thread] if pr == 1 else []
    replies, resolves = [], []

    def answer_retry(pr, rnd, model, verdict, head, last_head, **kwargs):
        report = pc.WORK / "prs" / str(pr) / f"r{rnd}-fix" / "fix-report.md"
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text("No code change was needed.\nReview thread reply 1: This is already covered.\nFIXED\n")
        return None, "fixer made no commit"

    def post_retry(pr, thread_id, body):
        replies.append(body)
        thread["comments"]["nodes"].append({
            "id": "chain-retry-reply", "body": body, "viewerDidAuthor": True,
            "author": {"login": "maintainer", "__typename": "User"},
        })
        return "chain-retry-reply"

    def resolve_retry(pr, thread_id, **_kwargs):
        resolves.append(thread_id)
        if len(resolves) == 1:
            raise RuntimeError("response lost")
        return True

    pc.fix = answer_retry
    pc.reply_review_thread = post_retry
    pc.resolve_review_thread = resolve_retry
    try:
        pc.review_thread_gate(1, "fix", "retry")
    except RuntimeError:
        pass
    result = pc.review_thread_gate(1, "fix", "retry")
    check("issue 734: retry resolves the bot thread without posting twice",
          (len(replies), len(resolves), result["state"]), (1, 2, "clear"))

with section("issue 734: a person joining a bot thread during its reply is not resolved"):
    w = World()
    w.pr(1, {"f1.py": "1\n"})
    thread = {"id": "PRRT_late_person", "path": "f1.py", "line": 1, "originalLine": 1, "isResolved": False,
              "comments": {"nodes": [{"body": "Please fix this line.",
                                         "author": {"login": "scanner[bot]", "__typename": "Bot"}}]}}
    pc.conversation_resolution_required = lambda branch: True

    def late_thread_snapshot(pr):
        if pr != 1:
            return []
        return [dict(thread, comments={"nodes": [dict(comment) for comment in thread["comments"]["nodes"]]})]

    pc.review_threads = late_thread_snapshot
    replies, resolves = [], []

    def answer_late_person(pr, rnd, model, verdict, head, last_head, **kwargs):
        report = pc.WORK / "prs" / str(pr) / f"r{rnd}-fix" / "fix-report.md"
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text("No code change was needed.\nReview thread reply 1: Existing checks cover this.\nFIXED\n")
        return None, "fixer made no commit"

    def post_late_person(pr, thread_id, body):
        replies.append(body)
        thread["comments"]["nodes"].extend([
            {"id": "chain-reply", "body": body, "viewerDidAuthor": True,
             "author": {"login": "maintainer", "__typename": "User"}},
            {"body": "Please leave this open for review.", "author": {"login": "reviewer", "__typename": "User"}},
        ])
        return "chain-reply"

    pc.fix = answer_late_person
    pc.reply_review_thread = post_late_person
    pc.resolve_review_thread = lambda pr, thread_id, **_kwargs: resolves.append(thread_id)
    result = pc.review_thread_gate(1, "fix", "late-person")
    check("issue 734: a late human comment keeps the thread open",
          (len(replies), resolves, result["state"], "@reviewer" in result.get("details", "")), (1, [], "needs-person", True))

with section("withdrawn approval, dry run"):
    w = World(); w.pr(1, {"f1.py": "1\n"}); w.pr(2, {"f2.py": "2\n"})
    pc.batch_step(ARGS)
    w.prs[900]["checks"] = "SUCCESS"; w.prs[1]["review"] = "CHANGES_REQUESTED"
    w.calls.clear(); said = []
    pc.DRY, pc.log = True, said.append
    pc.batch_step(ARGS)
    pc.DRY, pc.log = False, lambda m: None
    check("withdrawn dry: writes nothing, lands nothing, ends nothing",
          (w.writes(), w.lands, st(1)["status"], w.prs[900]["state"]), ([], [], "BATCH-READY", "OPEN"))
    check("withdrawn dry: logs the NEEDS-PERSON it would end", any("[dry] #1 would end NEEDS-PERSON" in m for m in said), True)
    check("withdrawn dry: the plan leaves #1 out", any("lands [2]" in m for m in said), True)

with section("pair clash"):
    w = World(); h1 = w.pr(1, {"a.py": "one\n"}); w.pr(2, {"a.py": "two\n"})
    pc.batch_step(ARGS)
    b = w.batch()
    check("pair clash: the later PR is held", (b["heads"], b["held"], st(2)["status"], w.chains), ({"1": h1}, [2], "BATCH-READY", []))

with section("main clash and old base"):
    w = World(); w.pr(1, {"a.py": "pr\n"}); h2 = w.pr(2, {"f2.py": "2\n"}); w.move_main({"a.py": "main\n"})
    pc.batch_step(ARGS)
    check("clash with main goes through the chain", ([c["pr"] for c in w.chains], w.batch()["heads"]), ([1], {"2": h2}))
    w = World(base_age_hours=72); w.pr(1, {"f1.py": "1\n"}); w.move_main({"m.py": "m\n"})
    pc.batch_step(ARGS)
    check("an old base goes through the chain, no batch", ([c["pr"] for c in w.chains], w.batch()["pr"], w.writes()), ([1], None, []))

with section("already on base and stacked"):
    w = World(); h1 = w.pr(1, {"f1.py": "1\n"}); w.pr(2, {"f2.py": "2\n"}); w.prs[2]["base"] = "pr1"
    w.g("push", "-q", "origin", f"{h1}:main")
    pc.batch_step(ARGS)
    check("already on base: ends MERGED", st(1)["status"], "MERGED")
    check("a stacked PR never enters a batch", (w.batch()["pr"], w.batch()["held"]), (None, [2]))

with section("dry run"):
    for stage in ("plan", "green", "red", "main moved", "pushed"):
        w = World(); w.pr(1, {"f1.py": "1\n"}); w.pr(2, {"f2.py": "2\n"})
        if stage != "plan":
            pc.batch_step(ARGS)
        if stage in ("green", "red"):
            w.prs[900]["checks"] = "SUCCESS" if stage == "green" else "FAILURE"
        if stage == "main moved":
            w.move_main({"m.py": "m\n"})
        if stage == "pushed":
            w.push(1, {"f1.py": "new\n"})
        snap = lambda: {str(f.relative_to(pc.WORK)): f.read_text() for f in pc.WORK.rglob("*") if f.is_file()}
        before, branches = snap(), w.remote_batches()
        w.calls.clear(); w.lands.clear(); w.chains.clear()
        said = []
        pc.DRY, pc.log = True, said.append
        pc.batch_step(ARGS)
        check(f"dry ({stage}): writes nothing", (w.writes(), w.lands, w.chains, snap() == before, w.remote_batches() == branches),
              ([], [], [], True, True))
        check(f"dry ({stage}): logs its decisions", any("[dry]" in m for m in said), True)

# ---------------------------------------------------------------- parallel review findings (A to K)
class Killed(BaseException):
    """The process dies: no `except Exception` runs."""


def die_after(w, verb):
    """The next `gh pr <verb>` reaches GitHub, then the process dies before anything is written locally."""
    def sh(*c, **k):
        r = w.sh(*c, **k)
        if c[:3] == ("gh", "pr", verb):
            pc.sh = w.sh
            raise Killed
        return r
    pc.sh = sh


def lap_that_dies():
    try:
        pc.batch_step(ARGS)
    except Killed:
        return True
    return False


def creates(w):
    return len([c for c in w.writes() if c[:2] == ("pr", "create")])


with section("A: fixer and main"):
    def fixed_on(verdict_name, files={"f1.py": "1\n"}, mode="batch"):
        """True when the fixer's worktree starts with main merged in."""
        w = World(); head = w.pr(1, files); main = w.move_main({"m.py": "m\n", "a.py": "main\n"})
        pc.CFG.land_mode = mode
        pc.issues_text = lambda info: ""
        seen = []
        def agent(role, model, brief, wt, d, pr, **kw):
            # a conflicting merge is aborted by fix() and handed to the fixer as worker_merge_head, to resolve in its own run
            seen.append(pc.sh("git", "-C", str(wt), "merge-base", "--is-ancestor", main, "HEAD").returncode == 0
                        or bool(pc.sh("git", "-C", str(wt), "diff", "--name-only", "--diff-filter=U").stdout.strip())
                        or kw.get("worker_merge_head") == main)
            return {}
        pc.run_agent = agent
        vp = tmp / verdict_name; vp.write_text(f"FAIL\nhead {head}\nFindings:\n- P1 x:1 - y\n")
        pc.fix(1, 1, "fix", vp, head, None)
        return seen
    check("A: the fixer merges main only for a conflict, a batch-red seed, a red merge check or pr mode (not a clean recent head in batch mode)",
          (fixed_on("verdict.md"), fixed_on("batch-red-1.md"), fixed_on("r1-fold-red.md"), fixed_on("verdict.md", {"a.py": "pr\n"}),
           fixed_on("verdict.md", mode="pr")),
          ([False], [True], [True], [True], [True]))

with section("B: config values"):
    def refused(land):
        try:
            cfg({"land": land})
        except SystemExit as e:
            return next(iter(land)) in str(e)
        except Exception:  # noqa: BLE001 - not the clear error
            return False
        return False
    for bad in (-1, float("nan"), float("inf"), "soon"):
        check(f"B: max_base_age_hours = {bad!r} is refused by name", refused({"max_base_age_hours": bad}), True)
    for bad in ("bad prefix", "../outside", "x..y"):
        check(f"B: batch_branch_prefix = {bad!r} is refused by name", refused({"batch_branch_prefix": bad}), True)

with section("C: killed after pr create"):
    w = World(); h1 = w.pr(1, {"f1.py": "1\n"})
    die_after(w, "create"); died = lap_that_dies()
    pc.batch_step(ARGS)
    b = w.batch() or {}
    check("C: the open batch PR is adopted, no second one",
          (died, creates(w), b.get("pr"), b.get("heads"), b.get("pending"), st(1).get("batch")),
          (True, 1, 900, {"1": h1}, None, 900))
    w.prs[900]["checks"] = "SUCCESS"; pc.batch_step(ARGS)
    check("C: the adopted batch lands", ([p for p, _, _ in w.lands], st(1)["status"]), ([900], "MERGED"))
    w = World(); w.pr(1, {"f1.py": "1\n"})
    die_after(w, "create"); lap_that_dies()
    w.prs[900]["head"] = w.base  # the open PR no longer holds the planned commit
    pc.batch_step(ARGS)
    check("C: a stray PR at another head is closed and a new one planned",
          (w.prs[900]["state"], creates(w), (w.batch() or {}).get("pr")), ("CLOSED", 2, 901))
    w = World(); h1 = w.pr(1, {"f1.py": "1\n"}); w.pr(2, {"f2.py": "2\n"})
    pc.batch_save(dict(pr=None, queue=[[1], [2]], held=[]))
    seen = []
    def no_create(*c, **k):
        if c[:3] == ("gh", "pr", "create"):
            seen.append(w.batch())
            raise Killed
        return w.sh(*c, **k)
    pc.sh = no_create; lap_that_dies(); pc.sh = w.sh
    check("C: the intent is on disk before the PR is created",
          [(s.get("pr"), s.get("pending"), s.get("heads"), bool(s.get("branch") and s.get("commit") and s.get("base") and s.get("opened"))) for s in seen],
          [(None, True, {"1": h1}, True)])
    pc.batch_step(ARGS)
    check("C: with no PR the intent is dropped and the same queued group is planned",
          ((w.batch() or {}).get("heads"), (w.batch() or {}).get("queue"), (w.batch() or {}).get("pending")), ({"1": h1}, [[2]], None))

with section("D: killed after closing a red batch of two"):
    w = World(); h1 = w.pr(1, {"f1.py": "1\n"}); w.pr(2, {"f2.py": "2\n"})
    pc.batch_step(ARGS); w.prs[900]["checks"] = "FAILURE"
    die_after(w, "close"); died = lap_that_dies()
    pc.batch_step(ARGS)
    check("D: the split queue survives", (died, (w.batch() or {}).get("heads"), (w.batch() or {}).get("queue")), (True, {"1": h1}, [[2]]))

with section("D: killed after closing a red batch of one"):
    w = World(); w.pr(1, {"f1.py": "1\n"})
    pc.batch_step(ARGS); w.prs[900]["checks"] = "FAILURE"
    die_after(w, "close"); died = lap_that_dies()
    pc.batch_step(ARGS)
    check("D: the fixer seed survives and runs, no new batch",
          (died, [(c["pr"], bool(c["seed"] and c["seed"].exists())) for c in w.chains], creates(w)), (True, [(1, True)], 1))
    w.chains.clear(); pc.set_state(1, status="RESTING"); pc.batch_step(ARGS)
    check("D: the seed is consumed once", (w.chains, (w.batch() or {}).get("fix")), ([], None))

with section("#741: the batch turn queues a fixer for resume"):
    w = World()
    w.pr(1, {"f1.py": "1\n"})
    pc.batch_step(ARGS, run_chains=False)
    h2 = w.pr(2, {"f2.py": "2\n"})
    w.prs[900]["checks"] = "FAILURE"
    pc.batch_step(ARGS, run_chains=False)
    queued = (w.batch() or {}).get("fix") or []
    pc.batch_step(ARGS, run_chains=False)
    check("#741: no fixer chain runs under the batch lock and another PR is planned",
          (w.chains, [(f["pr"], bool(f.get("seed"))) for f in queued], (w.batch() or {}).get("heads")),
          ([], [(1, True)], {"2": h2}))

with section("E: a member's check turned red"):
    for result in ("FAILURE", "CANCELLED"):
        w = World(); w.pr(1, {"f1.py": "1\n"}); h2 = w.pr(2, {"f2.py": "2\n"})
        pc.batch_step(ARGS)
        w.prs[900]["checks"] = "SUCCESS"; w.prs[1]["checks"] = result
        pc.batch_step(ARGS)
        check(f"E ({result}): nothing lands, the batch closes, #1 runs its chain, #2 is planned again",
              (w.lands, w.prs[900]["state"], [(c["pr"], c["seed"]) for c in w.chains], (w.batch() or {}).get("heads")),
              ([], "CLOSED", [(1, None)], {"2": h2}))

with section("F: labels"):
    for label in ("merge/hold", "hold", "do-not-merge", "status/blocked", "wontfix"):
        w = World(); w.pr(1, {"f1.py": "1\n"}); h2 = w.pr(2, {"f2.py": "2\n"})
        pc.batch_step(ARGS)
        w.prs[900]["checks"] = "SUCCESS"; w.prs[1]["labels"] = [label]
        pc.batch_step(ARGS)
        check(f"F ({label}): #1 is withdrawn and the batch closes",
              (w.lands, w.prs[900]["state"], st(1)["status"], (w.batch() or {}).get("heads")), ([], "CLOSED", "NEEDS-PERSON", {"2": h2}))
    got = []
    for labels in ([], [pc.CFG.human_label]):
        w = World(); w.pr(1, {"f1.py": "1\n"}); w.prs[1]["labels"] = [pc.CFG.human_label]
        pc.set_state(1, gate_at="2026-01-01T00:00:00Z", gate_comment=1)  # it passed the human gate
        pc.batch_step(ARGS)
        w.prs[900]["checks"] = "SUCCESS"; w.prs[1]["labels"] = labels
        pc.batch_step(ARGS)
        got.append(([p for p, _, _ in w.lands], st(1)["status"]))
    check("F: after the human gate a removed label withdraws, a kept one lands", got, [([], "NEEDS-PERSON"), ([900], "MERGED")])

with section("G: draft batch PR"):
    w = World(); w.pr(1, {"f1.py": "1\n"})
    pc.batch_step(ARGS)
    w.prs[900]["checks"] = "SUCCESS"; w.prs[900]["draft"] = True
    said = []; pc.log = said.append
    pc.batch_step(ARGS); w.pr(2, {"f2.py": "2\n"}); pc.batch_step(ARGS)
    check("G: a draft batch is never landed, readied, closed or replaced",
          (w.lands, [c[:2] for c in w.writes()], w.prs[900]["state"], (w.batch() or {}).get("pr")), ([], [("pr", "create")], "OPEN", 900))
    check("G: logged once", len([m for m in said if "draft" in m]), 1)

with section("H: a push while the batch lands"):
    w = World(); h1 = w.pr(1, {"f1.py": "1\n"}); w.pr(2, {"f2.py": "2\n"})
    pc.batch_step(ARGS); w.prs[900]["checks"] = "SUCCESS"
    def land(pr, head, reviewer, approve_only=False):
        w.push(1, {"f1.py": "late\n"})
        return w.land(pr, head, reviewer)
    pc.land = land
    pc.batch_step(ARGS)
    check("H: the pushed member stays BATCH-READY, the other ends MERGED", (st(1)["status"], st(2)["status"]), ("BATCH-READY", "MERGED"))

with section("K: cap"):
    w = World()
    for n in range(1, 23):
        w.pr(n, {f"f{n}.py": f"{n}\n"})
    pc.batch_step(ARGS)
    b = w.batch()
    check("K: one plan holds 20 PRs in rank order, the rest wait",
          (len(b["heads"]), b["held"], w.chains, st(21)["status"], st(22)["status"],
           sorted(map(int, b["heads"])) == sorted([r["number"] for r in pc.rank([p for p in pc.list_prs() if p["number"] < 900])][:20])),
          (20, [], [], "BATCH-READY", "BATCH-READY", True))

with section("L: excluded while it waits"):
    for line in ("1 operator hold", "branch:pr1 owned by someone else"):
        w = World(); w.pr(1, {"f1.py": "1\n"}); h2 = w.pr(2, {"f2.py": "2\n"})
        pc.batch_step(ARGS)
        w.prs[900]["checks"] = "SUCCESS"; pc.EXCLUDE.write_text(line + "\n")
        pc.batch_step(ARGS)
        check(f"L ({line.split()[0]}): the open batch closes, nothing lands, #2 is planned without #1",
              (w.lands, w.prs[900]["state"], st(1)["status"], (w.batch() or {}).get("heads"), w.chains),
              ([], "CLOSED", "BATCH-READY", {"2": h2}, []))
        w.prs[901]["checks"] = "SUCCESS"; pc.batch_step(ARGS); w.push(1, {"f1.py": "new\n"}); pc.batch_step(ARGS)
        check(f"L ({line.split()[0]}): skipped each lap, even after a push",
              ([p for p, _, _ in w.lands], st(1)["status"], (w.batch() or {}).get("heads"), w.chains),
              ([901], "BATCH-READY", None, []))
    w = World(); h1 = w.pr(1, {"f1.py": "1\n"}); pc.EXCLUDE.write_text("1 operator hold\n")
    pc.batch_step(ARGS)
    held = (creates(w), st(1)["status"])
    pc.EXCLUDE.write_text(""); pc.batch_step(ARGS)
    check("L: planned again once the exclusion is removed", (held, (w.batch() or {}).get("heads")), ((0, "BATCH-READY"), {"1": h1}))
    w = World(); w.pr(1, {"f1.py": "1\n"})
    pc.batch_step(ARGS); w.prs[900]["checks"] = "FAILURE"
    die_after(w, "close"); lap_that_dies()
    pc.EXCLUDE.write_text("1 operator hold\n"); pc.batch_step(ARGS)
    held = (w.chains[:], creates(w))
    pc.EXCLUDE.write_text(""); pc.batch_step(ARGS)
    check("L: an owed fixer seed waits out the exclusion",
          (held, [(c["pr"], bool(c["seed"])) for c in w.chains]), (([], 1), [(1, True)]))

# ---------------------------------------------------------------- resume and doctor
with section("resume"):
    w = World(); w.pr(1, {"f1.py": "1\n"})
    check("resume: batch mode runs the batch step", (pc.resume_all(ARGS), w.batch()["pr"]), ([], 900))
    w = World(); w.pr(1, {"f1.py": "1\n"}); pc.STOPFILE.write_text("stop")
    pc.resume_all(ARGS)
    check("resume: STOP file, no batch step", (w.batch(), w.writes()), (None, []))
    w = World(); w.pr(1, {"f1.py": "1\n"}); pc.CFG.land_mode = "pr"
    pc.resume_all(ARGS)
    check("rollback: pr mode lands a BATCH-READY PR through the chain", ([(c["pr"], bool(c["approved"])) for c in w.chains], w.batch()), ([(1, True)], None))

with section("doctor"):
    w = World(); w.pr(1, {"f1.py": "1\n"}); w.prs[1]["state"] = "MERGED"
    pc.run_janitor = lambda: None; pc.loop_alive = lambda *a: True
    pc.doctor()
    check("doctor leaves a merged BATCH-READY PR to resume", st(1)["status"], "BATCH-READY")

# ---------------------------------------------------------------- second review round (M1 to M10) and test gaps
def age_batch(w, minutes):
    b = w.batch()
    b["opened"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - minutes * 60))
    (pc.WORK / "batch.json").write_text(json.dumps(b))


with section("M1: the batch PR is never taken"):
    w = World(); w.pr(1, {"f1.py": "1\n"})
    pc.batch_step(ARGS)
    view = dict(w.view(900), author={"login": "owner"})
    check("M1: owner_reason names the open batch PR", pc.owner_reason(view, ""), "merge-flow batch PR")
    check("M1: by batch.json's number alone", pc.owner_reason(dict(view, headRefName="other"), ""), "merge-flow batch PR")
    check("M1: by the branch prefix alone",
          pc.owner_reason(dict(view, number=950, headRefName="merge-flow/batch-20260101-000000"), ""), "merge-flow batch PR")
    check("M1: pick lists it as owned", [r["owner"] for r in pc.rank([view], prios={})], ["merge-flow batch PR"])

with section("M2: a land that keeps failing"):
    w = World(); w.pr(1, {"f1.py": "1\n"})
    pc.batch_step(ARGS); w.prs[900]["checks"] = "SUCCESS"
    commit = w.batch()["commit"]
    tried = []
    pc.land = lambda pr, head, reviewer, approve_only=False: (tried.append(pr), "LAND-FAILED: STOP: BLOCKED\nnot green: {}")[1]
    pc.batch_step(ARGS)
    check("M2: the first failure is counted for the batch commit", (w.prs[900]["state"], (w.batch().get("land_tries") or {}).get(commit)), ("OPEN", 1))
    pc.batch_step(ARGS)
    check("M2: at 2 the batch closes with a one-line reason", (w.prs[900]["state"], ["\n" in r for r in closes(w)], w.batch()["pr"]), ("CLOSED", [False], None))
    check("M2: no new batch in that lap, the member waits", (creates(w), st(1)["status"], tried), (1, "BATCH-READY", [900, 900]))
    pc.batch_step(ARGS)
    check("M2: planned again next lap", (creates(w), w.batch().get("pr")), (2, 901))

with section("M3: skipped and neutral checks pass"):
    for result in ("SKIPPED", "NEUTRAL"):
        w = World()
        w.pr(1, {"f1.py": "1\n"})
        pc.batch_step(ARGS); w.prs[900]["checks"] = result
        pc.batch_step(ARGS)
        check(f"M3 ({result}): the batch lands", ([p for p, _, _ in w.lands], st(1)["status"]), ([900], "MERGED"))

with section("M3: unordered batch reruns wait, and unordered member checks block"):
    queued = [{"name": REQUIRED[0], "conclusion": "SUCCESS", "startedAt": "2026-12-01T00:00:00Z"},
              {"name": REQUIRED[0], "status": "QUEUED", "conclusion": ""}]
    queued += [{"name": name, "conclusion": "SUCCESS"} for name in REQUIRED[1:]]
    w = World(); w.pr(1, {"f1.py": "1\n"})
    pc.batch_step(ARGS)
    w.prs[900]["rollup"] = queued
    pc.batch_step(ARGS)
    check("M3: a queued rerun with unknown order does not use an older green result",
          (w.prs[900]["state"], w.lands), ("OPEN", []))

    w = World(); w.pr(1, {"f1.py": "1\n"})
    pc.batch_step(ARGS); w.prs[900]["checks"] = "SUCCESS"
    w.prs[1]["rollup"] = queued
    pc.batch_step(ARGS)
    check("M3: a member with an unordered queued rerun blocks batch landing",
          (w.lands, w.prs[900]["state"], [(c["pr"], c["seed"]) for c in w.chains]),
          ([], "CLOSED", [(1, None)]))

with section("M3: checks that never finish"):
    limit = pc.LIM["ci_wait_max_minutes"]
    for result in ("PENDING", "MISSING"):
        w = World(); w.pr(1, {"f1.py": "1\n"})
        pc.batch_step(ARGS); w.prs[900]["checks"] = result
        age_batch(w, limit - 5); pc.batch_step(ARGS)
        early = w.prs[900]["state"]
        age_batch(w, limit + 5); pc.batch_step(ARGS)
        check(f"M3 ({result}): waits inside the limit, closes after it",
              (early, w.prs[900]["state"], [f"checks did not finish in {limit} min" in r for r in closes(w)], st(1)["status"]),
              ("OPEN", "CLOSED", [True], "BATCH-READY"))

with section("M3: a check that is still running is not a slow batch (#1001)"):
    limit, most = pc.LIM["ci_wait_max_minutes"], pc.LIM.get("batch_ci_max_minutes", 360)

    def stamp(ago):
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - ago * 60))

    def checks(status, ago):
        return [{"name": c, "status": status, "conclusion": "", "startedAt": stamp(ago), "completedAt": stamp(ago)}
                for c in REQUIRED]

    for name, status, ago, age, state in (
            ("running past the wait", "IN_PROGRESS", limit, limit + 5, "OPEN"),
            ("started late but within its run limit", "IN_PROGRESS", 1, most + 5, "OPEN"),
            ("a job finished just now", "COMPLETED", 1, limit + 5, "OPEN"),
            ("queued, never started", "QUEUED", limit + 5, limit + 5, "CLOSED"),
            ("running past the most", "IN_PROGRESS", most + 5, most + 5, "CLOSED")):
        w = World()
        w.pr(1, {"f1.py": "1\n"})
        pc.batch_step(ARGS)
        rollup = checks(status, ago)
        if status == "COMPLETED":  # one job is done, the aggregate has not started yet
            rollup = [dict(rollup[0], name="a job", conclusion="SUCCESS")]
        w.prs[900]["rollup"] = rollup
        age_batch(w, age)
        pc.batch_step(ARGS)
        check(f"M3 (#1001, {name}): batch is {state}, strikes only when closed",
              (w.prs[900]["state"], bool(st(1).get("batch_strikes"))), (state, state == "CLOSED"))

    w = World()
    w.pr(1, {"f1.py": "1\n"})
    pc.batch_step(ARGS)
    runner_check = next((c for c in REQUIRED if c.casefold() == "ci/tests"), REQUIRED[0])
    run_id = 998
    run_url = f"https://github.com/{REPO}/actions/runs/{run_id}/job/9981"
    rollup = [{"name": c, "status": "SUCCESS", "conclusion": "SUCCESS", "completedAt": stamp(limit + 10)}
              for c in REQUIRED]
    rollup = [dict(c, status="QUEUED", conclusion="", detailsUrl=run_url) if c["name"] == runner_check else c
              for c in rollup]
    w.prs[900]["rollup"] = rollup
    real_gh_json = pc.gh_json

    def queued_job_api(*args):
        if args[:1] == ("api",) and args[1].endswith(f"/actions/runs/{run_id}/jobs?per_page=100"):
            return {"jobs": [{"id": 9981, "name": "ci/agent-shell-sandbox-macos", "status": "queued",
                              "runner_id": None, "runner_name": None, "labels": ["self-hosted", "macos-15"],
                              "steps": []}]}
        return real_gh_json(*args)

    pc.gh_json = queued_job_api
    age_batch(w, limit + 10)
    pc.batch_step(ARGS)
    pc.batch_step(ARGS)
    pc.gh_json = real_gh_json
    comments = [c[c.index("--body") + 1] for c in w.writes()
                if c[:2] == ("pr", "comment") and c[2] == "900"]
    check("M3 (#998): a queued job with no runner waits without a strike or duplicate batch",
          (w.prs[900]["state"], st(1).get("batch_strikes"), creates(w), len(comments),
           "macos-15" in comments[0] if comments else False),
          ("OPEN", None, 1, 1, True))

    w = World()
    w.pr(1, {"f1.py": "1\n"})
    pc.batch_step(ARGS)
    rollup = checks("QUEUED", limit + 5)
    rollup.append({"name": "optional/deploy", "status": "IN_PROGRESS", "startedAt": stamp(5)})
    w.prs[900]["rollup"] = rollup
    age_batch(w, limit + 5)
    pc.batch_step(ARGS)
    check("M3 (#1001): optional running check does not hold queued required checks",
          (w.prs[900]["state"], bool(st(1).get("batch_strikes"))), ("CLOSED", True))

with section("M3: land() marks the batch land"):
    w = World()
    w.pr(1, {"f1.py": "1\n"})
    pc.land = ORIG["land"]
    pc.SHARED_BATCH_PUBLISHER = guard(w, [1])
    pc.batch_save(dict(pr=900, heads={}, queue=[], held=[]))
    ran = []
    pc.pr_info = lambda n: dict(author={"login": "owner"})
    pc.sh = lambda *c, **k: (ran.append(c), ok_proc())[1]
    pc.land(900, "h" * 40, "r"); pc.land(1, "h" * 40, "r", approve_only=True)
    check("M3: only the batch PR's land gets --batch", ["--batch" in c for c in ran if any(str(x).endswith("land_pr.py") for x in c)], [True, False])

with section("M4: the same head red twice"):
    w = World(); h1 = w.pr(1, {"f1.py": "1\n"})
    pc.batch_step(ARGS); w.prs[900]["checks"] = "FAILURE"; pc.batch_step(ARGS)
    first = ([c["pr"] for c in w.chains], (st(1).get("batch_reds") or {}).get(h1))
    check("M4: the first red goes to a fixer and is counted", first, ([1], 1))
    w.chains.clear(); w.ready(1)  # the fixer changed nothing: the same head waits again
    pc.batch_step(ARGS); w.prs[901]["checks"] = "FAILURE"
    rows = pc.batch_step(ARGS)
    check("M4: the second red of that head rests it, no fixer",
          (w.chains, st(1)["status"], REQUIRED[0] in st(1).get("why", ""), (st(1).get("batch_reds") or {}).get(h1), w.prs[901]["state"], rows),
          ([], "RESTING", True, 2, "CLOSED", [(1, "RESTING")]))
    w = World(); h1 = w.pr(1, {"f1.py": "1\n"})
    pc.batch_step(ARGS); w.prs[900]["checks"] = "FAILURE"; pc.batch_step(ARGS)
    w.chains.clear(); h2 = w.push(1, {"f1.py": "fixed\n"}); w.ready(1)
    pc.batch_step(ARGS); w.prs[901]["checks"] = "FAILURE"; pc.batch_step(ARGS)
    check("M4: a new head starts its own count", ([c["pr"] for c in w.chains], st(1)["status"]), ([1], "BATCH-READY"))

with section("M5: one root per window"):
    w = World()
    heads = {n: w.pr(n, {f"f{n}.py": f"{n}\n"}) for n in (1, 2, 3)}
    w.g("fetch", "-q", "origin", *(f"refs/pull/{n}/head" for n in heads), cwd=w.repo)
    real_build = merge_flow._build_tree
    def two_roots(repo, hs):
        if len(hs) != 3:
            return real_build(repo, hs)
        big, levels = real_build(repo, hs[:2])
        return big + real_build(repo, hs[2:])[0], levels
    merge_flow._build_tree = two_roots
    try:
        r = merge_flow.plan(w.repo, w.base, [merge_flow.Head(n, h, frozenset({f"f{n}.py"})) for n, h in heads.items()])
    finally:
        merge_flow._build_tree = real_build
    check("M5: only the largest root lands, the rest wait", (r["landed"], r["held"], r["prs"]), ([1, 2], [3], [1, 2, 3]))
    check("M5: the window sits on main and verifies",
          (w.g("rev-parse", f"{r['window_commit']}^1", cwd=w.repo), merge_flow.verify(w.repo, w.base, {n: heads[n] for n in r["landed"]}, r["window_commit"])),
          (w.base, []))

with section("M6 / gap: a batch closed by hand"):
    w = World(); w.pr(1, {"f1.py": "1\n"})
    pc.batch_step(ARGS)
    w.prs[900]["state"] = "CLOSED"
    pc.batch_step(ARGS)
    check("hand-closed: a batch-close row says found CLOSED", [(r["batch"], r["why"]) for r in ledger_rows("batch-close")], [(900, "found CLOSED")])
    check("hand-closed: cleared, the member stays BATCH-READY", (w.batch()["pr"], st(1)["status"], st(1).get("batch")), (None, "BATCH-READY", None))
    check("M6: no new batch in the same lap", creates(w), 1)
    pc.batch_step(ARGS)
    check("hand-closed: planned again next lap", (creates(w), w.batch().get("pr")), (2, 901))

with section("M8: rollback respects a withdrawn approval"):
    for name, change in (("draft", dict(draft=True)), ("dismissed", dict(review="REVIEW_REQUIRED")),
                         ("changes requested", dict(review="CHANGES_REQUESTED")), ("hold label", dict(labels=["hold"])), ("gate label", {})):
        w = World(); w.pr(1, {"f1.py": "1\n"}); pc.CFG.land_mode = "pr"; w.prs[1].update(change)
        if name == "gate label":
            pc.set_state(1, gate_at="2026-01-01T00:00:00Z", gate_comment=1)
        pc.resume_all(ARGS)
        check(f"M8 ({name}): NEEDS-PERSON, no chain", (st(1)["status"], w.chains), ("NEEDS-PERSON", []))
    for state in ("MERGED", "CLOSED"):
        w = World(); w.pr(1, {"f1.py": "1\n"}); pc.CFG.land_mode = "pr"; w.prs[1]["state"] = state
        pc.resume_all(ARGS)
        check(f"M8: resume records {state} for a PR GitHub says is {state}", st(1)["status"], state)

with section("gap: rollback with a moved head"):
    w = World(); w.pr(1, {"f1.py": "1\n"}); pc.CFG.land_mode = "pr"; w.push(1, {"f1.py": "new\n"})
    pc.resume_all(ARGS)
    check("rollback: a moved head runs the chain with approved None", [(c["pr"], c["approved"]) for c in w.chains], [(1, None)])

with section("M9: one bad head"):
    w = World(); w.pr(1, {"f1.py": "1\n"}); h2 = w.pr(2, {"f2.py": "2\n"})
    w.g("checkout", "-q", "--orphan", "lost"); w.g("rm", "-rqf", ".")
    orphan = w.commit({"z.py": "z\n"}, "no common history")
    w.g("push", "-qf", "origin", "lost:pr1", "lost:refs/pull/1/head")
    w.prs[1]["head"] = orphan; w.ready(1)
    pc.batch_step(ARGS)
    check("M9: the others are still planned", ((w.batch() or {}).get("heads"), (w.batch() or {}).get("held"), st(1)["status"]), ({"2": h2}, [1], "BATCH-READY"))
    check("M9: a ledger row says why #1 is held", any("#1" in r.get("why", "") and "git" in r.get("why", "") for r in LEDGER_ROWS if r["stage"].startswith("batch-")
          and 1 in (r.get("held") or r.get("prs") or [])), True)

with section("M10: every batch row says why"):
    del LEDGER_ROWS[:]
    w = World(); w.pr(1, {"f1.py": "1\n"}); w.pr(2, {"f2.py": "2\n"})
    pc.batch_step(ARGS); w.prs[900]["checks"] = "SUCCESS"
    real_verify = merge_flow.verify
    merge_flow.verify = lambda *a: ["not the approved heads"]
    pc.batch_step(ARGS)
    merge_flow.verify = real_verify
    pc.land = lambda pr, head, reviewer, approve_only=False: "LAND-FAILED: STOP: approval refused"
    pc.batch_step(ARGS); w.prs[901]["checks"] = "SUCCESS"; pc.batch_step(ARGS)
    w.prs[901]["checks"] = "FAILURE"; pc.batch_step(ARGS)  # split
    whys = [r.get("why", "") for r in LEDGER_ROWS if r["stage"] == "batch-land"]
    check("M10: the verify row carries the problems", any("not the approved heads" in x for x in whys), True)
    check("M10: the refused-land row carries the error", any("approval refused" in x for x in whys), True)
    split = [r.get("why", "") for r in LEDGER_ROWS if r["stage"] == "batch-split"]
    check("M10: the split row names the groups", [("[1]" in x or "#1" in x) and ("[2]" in x or "#2" in x) for x in split], [True])
    w = World(); h1 = w.pr(1, {"f1.py": "1\n"}); w.pr(2, {"f2.py": "2\n"})
    pc.batch_step(ARGS); w.g("push", "-q", "origin", f"{h1}:refs/heads/main"); w.prs[900]["state"] = "MERGED"; pc.batch_step(ARGS)
    check("M10: the missing-head row says which", any("#2" in r.get("why", "") for r in LEDGER_ROWS if r["stage"] == "batch-land" and r.get("missing")), True)
    w = World(); w.pr(1, {"f1.py": "1\n"})
    def broken(*a):
        raise RuntimeError("planner broke")
    pc.batch_plan = broken
    rows = pc.batch_step(ARGS)
    check("M10: a failed lap's row carries the error", ["planner broke" in r.get("why", "") for r in ledger_rows("batch-plan")], [True])
    bare = sorted({r["stage"] for r in LEDGER_ROWS if r["stage"].startswith("batch-") and not (isinstance(r.get("why"), str) and r["why"].strip())})
    check("M10: no batch row without a why", bare, [])

with section("T6: an unchanged plan is logged once"):
    w = World(); w.pr(1, {"f1.py": "1\n"}); w.prs[1]["base"] = "release"
    for _ in range(3):
        pc.batch_step(ARGS)
    check("T6: one batch-plan row for three equal plans", len(ledger_rows("batch-plan")), 1)
    w.pr(2, {"f2.py": "2\n"}); pc.batch_step(ARGS)
    check("T6: a changed plan is logged", len(ledger_rows("batch-plan")), 2)

with section("T4: owner text after a rollback"):
    w = World(); h = w.pr(1, {"f1.py": "1\n"}); pc.CFG.land_mode = "pr"
    check("T4: pr mode", pc.owner_reason(w.view(1), ""), "approved; resume lands it")

with section("T7: a queued rerun is the newest run"):
    w = World(); w.pr(1, {"f1.py": "1\n"})
    pc.batch_step(ARGS)
    real_view = w.view
    def rerun(n):
        v = real_view(n)
        if n == 900:
            v["statusCheckRollup"] = [dict(name=c, status="QUEUED", conclusion="") for c in REQUIRED] + [
                dict(name=c, conclusion="FAILURE", startedAt="2026-01-01T00:00:00Z") for c in REQUIRED]
        return v
    w.view = rerun
    pc.batch_step(ARGS)
    check("T7: the batch waits for the rerun", (w.prs[900]["state"], w.chains), ("OPEN", []))

for result in ("ERROR", "TIMED_OUT", "CANCELLED", "STARTUP_FAILURE", "ACTION_REQUIRED"):
    with section(f"gap: red status {result}"):
        w = World(); w.pr(1, {"f1.py": "1\n"}); w.pr(2, {"f2.py": "2\n"})
        pc.batch_step(ARGS); w.prs[900]["checks"] = result
        pc.batch_step(ARGS)
        check(f"red ({result}): the batch splits", (w.prs[900]["state"], (w.batch() or {}).get("queue")), ("CLOSED", [[1], [2]]))

with section("gap: a red batch of three"):
    w = World()
    for n in (1, 2, 3):
        w.pr(n, {f"f{n}.py": f"{n}\n"})
    pc.batch_step(ARGS); w.prs[900]["checks"] = "FAILURE"
    pc.batch_step(ARGS)
    check("red 3: splits [[1, 2], [3]]", w.batch()["queue"], [[1, 2], [3]])

with section("gap: the seed text"):
    w = World(); h1 = w.pr(1, {"f1.py": "1\n"})
    pc.batch_step(ARGS); base = w.batch()["base"]; w.prs[900]["checks"] = "FAILURE"
    pc.batch_step(ARGS)
    check("red 1: the seed text, exactly", w.chains[0]["seed"].read_text(),
          f"FAIL\nhead {h1}\nFindings:\n- P1 batch-ci:0 - the batch PR #900 (this PR merged with main at {base}) failed "
          f"{', '.join(REQUIRED)} (https://github.com/{REPO}/actions/runs/7900/job/1) - merge origin/main into this branch, reproduce the "
          "failure and fix it red-first, or end BLOCKED with the evidence\n")

with section("gap: the branch prefix"):
    w = World(); w.pr(1, {"f1.py": "1\n"}); pc.CFG.batch_branch_prefix = "x/y"
    pc.batch_step(ARGS)
    b = w.batch()
    check("prefix: the batch branch uses batch_branch_prefix",
          (bool(re.fullmatch(r"x/y-\d{8}-\d{6}", b["branch"])), w.g("rev-parse", b["branch"], cwd=w.up) == b["commit"]), (True, True))

with section("gap: linked issues from GitHub"):
    w = World(); w.pr(1, {"f1.py": "1\n"}); w.prs[1]["text"] = "No keyword here."
    pc.batch_step(ARGS)
    check("issues: closingIssuesReferences alone links the issue", "Refs #100" in w.prs[900]["body"], True)

with section("gap: the review brief's base"):
    w = World(); w.pr(1, {"f1.py": "1\n"}); w.move_main({"m.py": "m\n"})
    class Briefed(Exception):
        pass
    seen = []
    def render(tpl, **kv):
        seen.append(kv["MAIN"])
        raise Briefed
    pc.render, pc.issues_text, pc.public_pr_body = render, lambda info: "", lambda info: ""
    try:
        pc.review(1, 1, "review", "rev", False)
    except Briefed:
        pass
    check("review: MAIN is the merge-base for a behind-but-clean PR", seen, [w.base])

def reordered_window():
    """Three heads that merge cleanly in any order, to different files: git's three-way merge of repeated lines depends on
    the order. Every commit of the window is a clean merge and it sits on base, so only the file check can refuse it."""
    w = World()
    text = lambda s: "".join(c + "\n" for c in s)
    w.base = w.commit({"f": text("cbbbbbbccaa")}, "base f")
    w.g("push", "-q", "origin", "main")
    heads = {n: w.pr(n, {"f": text(s)}) for n, s in ((1, "cbbbbbbccccaa"), (2, "cbbbbbbbccbccaa"), (3, "cbbbbbbcbcccaa"))}
    w.g("fetch", "-q", "origin", *(f"refs/pull/{n}/head" for n in heads), cwd=w.repo)
    window = merge_flow.merge(w.repo, heads[1], heads[3], "x")  # the planner pairs 1 with 2 first; this pairs 1 with 3
    window = merge_flow.merge(w.repo, window, heads[2], "y")
    return w, heads, merge_flow.merge(w.repo, w.base, window, "window")


with section("gap: verify and the window's files"):
    w, heads, window = reordered_window()
    problems = merge_flow.verify(w.repo, w.base, heads, window)
    check("verify: clean merges in another order with other files are refused",
          problems, ["the window's files differ from the listed heads merged onto base"])

# ---------------------------------------------------------------- final review (P, Q)
with section("P: a member's check is not green"):
    for result in ("PENDING", "MISSING"):
        w = World(); w.pr(1, {"f1.py": "1\n"}); h2 = w.pr(2, {"f2.py": "2\n"})
        pc.batch_step(ARGS)
        w.prs[900]["checks"] = "SUCCESS"; w.prs[1]["checks"] = result
        pc.batch_step(ARGS)
        check(f"P ({result}): nothing lands, the batch closes, #1 runs its chain, #2 is planned again",
              (w.lands, w.prs[900]["state"], [(c["pr"], c["seed"]) for c in w.chains], (w.batch() or {}).get("heads")),
              ([], "CLOSED", [(1, None)], {"2": h2}))
        check(f"P ({result}): a one-line reason names the member and says not green",
              ["#1" in r and "#2" not in r and "not green" in r and "\n" not in r for r in closes(w)], [True])


def close_timeout(w, num):
    age_batch(w, pc.LIM["ci_wait_max_minutes"] + 5)
    return pc.batch_step(ARGS)


def close_tries(w, num):
    w.prs[num]["checks"] = "SUCCESS"
    pc.land = lambda pr, head, reviewer, approve_only=False: "LAND-FAILED: STOP: approval refused"
    pc.batch_step(ARGS)
    return pc.batch_step(ARGS)


def close_by_hand(w, num):
    w.prs[num]["state"] = "CLOSED"
    w.g("update-ref", "-d", f"refs/heads/{w.prs[num]['branch']}", cwd=w.up)  # or a replan in this second hits its name
    return pc.batch_step(ARGS)


def close_verify(w, num):
    w.prs[num]["checks"] = "SUCCESS"
    real = merge_flow.verify
    merge_flow.verify = lambda *a: ["not the approved heads"]
    try:
        return pc.batch_step(ARGS)
    finally:
        merge_flow.verify = real


for kind, trigger, reason in (("timeout", close_timeout, "checks did not finish"), ("land tries", close_tries, "did not land in 2 tries"),
                              ("closed by hand", close_by_hand, "found CLOSED"), ("verify", close_verify, "not the approved heads")):
    with section(f"Q: {kind}, same head twice"):
        w = World(); h1 = w.pr(1, {"f1.py": "1\n"})
        pc.batch_step(ARGS); trigger(w, 900)
        first = (st(1)["status"], (st(1).get("batch_strikes") or {}).get(h1), w.batch().get("pr"))
        check(f"Q ({kind}): the first close is one strike, the member waits", first, ("BATCH-READY", 1, None))
        pc.batch_step(ARGS)
        again = (creates(w), w.batch().get("heads"))
        rows = trigger(w, 901)
        pc.batch_step(ARGS)
        check(f"Q ({kind}): planned again, then the second close rests it with the reason, no third batch",
              (again, st(1)["status"], reason in st(1).get("why", ""), (st(1).get("batch_strikes") or {}).get(h1), rows,
               creates(w), w.batch().get("pr"), w.chains),
              ((2, {"1": h1}), "RESTING", True, 2, [(1, "RESTING")], 2, None, []))
    with section(f"Q: {kind}, a new push"):
        w = World(); h1 = w.pr(1, {"f1.py": "1\n"})
        pc.batch_step(ARGS); trigger(w, 900)
        h2 = w.push(1, {"f1.py": "new\n"}); w.ready(1)
        pc.batch_step(ARGS); trigger(w, 901)
        check(f"Q ({kind}): a new head starts at 0",
              (st(1)["status"], (st(1).get("batch_strikes") or {}).get(h2)), ("BATCH-READY", 1))

# ---------------------------------------------------------------- land_pr.py --approve-only, against a fake gh on PATH
with section("land_pr.py"):
    fake = tmp / "fakegh"; fake.mkdir()
    (fake / "gh").write_text(f"""#!{sys.executable}
import json, os, sys
d = os.environ["FAKE_GH"]; a = sys.argv[1:]
w = json.load(open(d + "/world.json"))
open(d + "/calls.jsonl", "a").write(json.dumps(a) + "\\n")
if a[:2] == ["auth", "token"]: print("tok")
elif a[0] == "api" and "/rules/branches/" in a[1]:
    print(json.dumps([{{"type": "required_status_checks", "parameters": {{"required_status_checks":
        [{{"context": c}} for c in {REQUIRED!r}]}}}}]))
elif a[0] == "api" and "/protection/required_status_checks" in a[1]:
    print(json.dumps({{"contexts": [], "checks": []}}))
elif a[0] == "api" and "check-runs?check_name=dod/ready-for-review" in a[1]:
    print(json.dumps({{"check_runs": []}}))
elif a[:2] == ["pr", "view"]:
    pr = dict(w["pr"])
    if w["moves"] and os.path.exists(d + "/approved"): pr["headRefOid"] = "d" * 40
    readied = any(json.loads(x)[:2] == ["pr", "ready"] for x in open(d + "/calls.jsonl"))  # the merge bot merges a ready, approved PR
    if w["merges"] and readied:
        pr.update(state="MERGED", mergeCommit={{"oid": "c" * 40}})
    print(json.dumps(pr))
elif a[:2] == ["pr", "review"]: open(d + "/approved", "w").close()
elif a[0] == "api" and any(x.endswith("/reviews") for x in a):
    if "POST" in a: open(d + "/approved", "w").close(); print("{{}}")
    else: print(w["reviews"])
""")
    (fake / "gh").chmod(0o755)
    head = "a" * 40
    def land_pr(status="BEHIND", reviews="", flag=True, check_result="SUCCESS", moves=False, merges=False, batch=False):
        pr = {"state": "OPEN", "isDraft": True, "author": {"login": "owner"}, "headRefOid": head,
              "baseRefOid": "b" * 40, "baseRefName": "main", "mergeStateStatus": status,
              "reviewDecision": "", "statusCheckRollup": [{"name": c, "conclusion": check_result} for c in REQUIRED],
              "mergedBy": None, "mergeCommit": None}
        (fake / "world.json").write_text(json.dumps(dict(pr=pr, reviews=reviews, moves=moves, merges=merges)))
        (fake / "approved").unlink(missing_ok=True)
        (fake / "calls.jsonl").write_text("")
        landing = World()  # its own claim store: an effect is recorded once per claim generation
        env = {**os.environ, "PATH": str(fake) + os.pathsep + os.environ["PATH"], "FAKE_GH": str(fake), "KIT_REPO": REPO,
               "KIT_MERGER": "bot", "KIT_CHECKS": ",".join(REQUIRED), "KIT_WORK": str(tmp / "landwork"),
               "KIT_CHECKOUT": str(landing.repo),
               "PR_CHAIN_LANDING_OWNERS": claim_context(landing, 1, head, batch)}  # the context land() passes the helper
        p = subprocess.run([sys.executable, "-B", str(root / "agent-kit/land/land_pr.py"), "1", head, "bot", head, "rev",
                            *(["--approve-only"] if flag else []), *(["--batch"] if batch else [])], capture_output=True, text=True, env=env, timeout=60)
        calls = [json.loads(x) for x in (fake / "calls.jsonl").read_text().splitlines()]
        posted = lambda c: "POST" in c and any(x.endswith("/reviews") for x in c)
        did = [("status" if any("/statuses/" in x for x in c) else "review" if posted(c) else c[1]) for c in calls
               if c[:1] == ["pr"] and c[1] in ("review", "ready", "merge") or posted(c) or any("/statuses/" in x for x in c)]
        land_pr.calls = calls
        return p.returncode, did, p.stdout + p.stderr
    for status in ("BEHIND", "DIRTY"):
        rc, did, out = land_pr(status)
        check(f"approve-only ({status}): status, approval and ready (the sequence a live batch landed with), no merge", (rc, did), (0, ["status", "review", "ready"]))
    rc, did, out = land_pr(reviews=f"bot {head}")
    check("approve-only: this head already approved -> no second approval", (rc, did), (0, ["status", "ready"]))
    rc, did, out = land_pr(reviews=f"bot {'c' * 40}\nsomeone {head}")
    check("approve-only: another head or account does not count", (rc, did), (0, ["status", "review", "ready"]))
    rc, did, out = land_pr(check_result="FAILURE")
    check("approve-only: a red check still stops", (rc != 0, did), (True, []))
    rc, did, out = land_pr(flag=False)
    check("without the flag BEHIND still stops before any write", (rc != 0, did, "is BEHIND" in out), (True, [], True))
    with section("M7 / T5 approve-only"):
        log_file = tmp / "landwork" / "landings.jsonl"
        log_file.unlink(missing_ok=True)
        rc, did, out = land_pr()
        post = [c for c in land_pr.calls if "POST" in c and any(x.endswith("/reviews") for x in c)]
        check("M7: the approval is a REST review pinned to the head",
              [(f"repos/{REPO}/pulls/1/reviews" in c, f"commit_id={head}" in c, "event=APPROVE" in c) for c in post], [(True, True, True)])
        rows = [json.loads(x) for x in log_file.read_text().splitlines()] if log_file.exists() else []
        check("T5: approve-only writes its landings row", [(r.get("approve_only"), r.get("head"), r.get("approver")) for r in rows],
              [(True, head, "bot")])
        rc, did, out = land_pr(moves=True)
        check("M7: a head that moved during the approval exits non-zero, not readied",
              (rc != 0, "head moved" in out, did), (True, True, ["status", "review"]))
        rc, did, out = land_pr(reviews=f"bot {head}", moves=False)
        check("M7: a deduped approval still exits 0", rc, 0)
    with section("M2 approve once"):
        rc, did, out = land_pr("CLEAN", reviews=f"bot {head}", flag=False, merges=True)
        check("M2: a land of a head already approved posts no second approval", (rc, did), (0, ["status", "ready"]))
        rc, did, out = land_pr("CLEAN", flag=False, merges=True)
        check("M2: a land of an unapproved head approves once", (rc, did.count("review")), (0, 1))
    with section("M3 land_pr"):
        for result in ("SKIPPED", "NEUTRAL"):
            rc, did, out = land_pr("CLEAN", flag=False, merges=True, check_result=result, batch=True)
            check(f"M3: a batch land passes a required check that ended {result}", (rc, "review" in did), (0, True))
            rc, did, out = land_pr("CLEAN", flag=False, merges=True, check_result=result)
            check(f"M3: a PR land treats required {result} as non-red", (rc, "review" in did), (0, True))

for name in sorted(KNOWN_GAPS - set(gaps)):
    print(f"FAIL {name}: listed in KNOWN_GAPS but never ran"); fails.append(name)
print("\nFAILED: " + ", ".join(fails) if fails else f"\nall batch landing checks passed; {len(gaps)} known gaps (#464)")
sys.exit(1 if fails else 0)
