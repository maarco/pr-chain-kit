"""#731, step 2: a pass that finds nothing asks GitHub nothing when a process of this host just read the same lists, and one
list of the claims serves a whole pass. What a pass does find is always decided on fresh answers."""
import contextlib
import importlib
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
HOME = pathlib.Path(tempfile.mkdtemp(prefix="gh731-fewer-"))
os.environ.update(HOME=str(HOME), PR_CHAIN_STATE_DIR=str(HOME / "state"), GH_TOKEN="ghp_" + "A" * 36)
gh_line = importlib.import_module("gh_line")
github = importlib.import_module("github")
shared_authority = importlib.import_module("shared_authority")
shared_steps = importlib.import_module("shared_steps")

LAST_PAGE = {"hasNextPage": False, "endCursor": None}


class GitHub:
    """Stands for gh. Answers the list reads from `prs` and `issues` and notes the kind of every request."""

    def __init__(self, prs=(), issues=()):
        self.prs, self.issues, self.sent = list(prs), list(issues), []

    def __call__(self, argv, **_kw):
        a = argv[1:]
        text = " ".join(a)
        if a[:2] == ["api", "user"]:
            return subprocess.CompletedProcess(argv, 0, "chainbot", "")
        if "pullRequests(states:OPEN" in text:
            nodes = [{"number": p["number"], "reviewDecision": None, "mergeStateStatus": "CLEAN",
                      "closingIssuesReferences": {"nodes": []}} for p in self.prs]
            kind, data = "links", {"data": {"repository": {"pullRequests": {"pageInfo": LAST_PAGE, "nodes": nodes}}}}
        elif "issueDependenciesSummary" in text:
            nodes = [{"number": i["number"], "issueDependenciesSummary": {"blockedBy": 0}} for i in self.issues]
            kind, data = "dependencies", {"data": {"repository": {"issues": {"pageInfo": LAST_PAGE, "nodes": nodes}}}}
        elif "/pulls?" in text:
            kind, data = "pulls", self.prs
        elif "/issues?" in text:
            kind, data = "issues", self.issues
        else:
            raise AssertionError(f"an unexpected request: {text}")
        self.sent.append(kind)
        return subprocess.CompletedProcess(argv, 0, ("HTTP/2.0 200 OK\r\n\r\n" if "-i" in a else "") + json.dumps(data), "")


def issue(number, *labels, assignee=None):
    return {"number": number, "title": "t", "state": "open", "labels": [{"name": name} for name in labels],
            "assignees": [{"login": assignee}] if assignee else [], "updated_at": "2026-12-01T00:00:00Z"}


@contextlib.contextmanager
def stands_for_gh(gh, **values):
    """`gh` as the gh program, an own state folder, and these [tuning] values."""
    stock, folder, setting = dict(gh_line.SETTINGS), os.environ["PR_CHAIN_STATE_DIR"], gh_line.setting
    values = {"gh_wait_max_seconds": 3600, **values}
    os.environ["PR_CHAIN_STATE_DIR"] = tempfile.mkdtemp(prefix="gh731-state-", dir=HOME)
    gh_line.SETTINGS.update({name: (value, *stock.get(name, (0, 0, 0, "", ""))[1:]) for name, value in values.items()})
    gh_line.setting = lambda name: gh_line.SETTINGS[name][0]
    github.set_spawn(gh)
    try:
        yield
    finally:
        os.environ["PR_CHAIN_STATE_DIR"] = folder
        gh_line.SETTINGS.clear()
        gh_line.SETTINGS.update(stock)
        gh_line.setting = setting
        github.set_spawn(None)


class Passes(unittest.TestCase):
    def setUp(self):
        self.work = pathlib.Path(tempfile.mkdtemp(prefix="gh731-work-", dir=HOME))

    def choose(self):
        """One `pr-chain auto` pass as its own process would make it: a new client on the project's shared cache."""
        client = github.Client("o/r", self.work)
        authority = types.SimpleNamespace(read=lambda resource: None)
        pc = types.SimpleNamespace(
            REPO="o/r", CFG=types.SimpleNamespace(branch="main"), NO_BUILD=self.work / "NO-BUILD", DRY=False, BLOCK_LABELS=(),
            log=lambda message: None, gh_client=lambda: client, excluded_issues=dict, build_history=dict,
            local_issue_work=lambda *args, **kw: "")
        ctx = types.SimpleNamespace(pc=pc, pr=None, external_entry="auto", external_context={},
                                    shared=types.SimpleNamespace(authority=authority, workflow={}, config={}))
        settings = {"eligible_labels": ["ready"], "blocked_labels": []}
        with patch.object(shared_steps, "_settings", lambda _ctx, _step: settings):
            return shared_steps._choose(ctx)

    def test_a_pass_that_finds_nothing_asks_nothing_when_the_lists_were_just_read(self):
        gh = GitHub(issues=[issue(1, "bug"), issue(2, "ready", assignee="someone")])
        with stands_for_gh(gh, gh_write_gap_seconds=0):
            self.assertIsNone(self.choose())
            self.assertEqual(sorted(gh.sent), ["issues", "links", "pulls"])
            for _ in range(3):
                self.assertIsNone(self.choose())
            self.assertEqual(len(gh.sent), 3)
            gh_line.SETTINGS["gh_shared_read_seconds"] = (0.01, 0, 3600, "seconds", "")
            time.sleep(0.05)
            self.assertIsNone(self.choose())  # too old now
            self.assertEqual(len(gh.sent), 6)

    def test_work_is_chosen_on_fresh_lists_only(self):
        gh = GitHub(issues=[issue(5, "ready")])
        with stands_for_gh(gh):
            self.assertEqual(self.choose()["number"], 5)
            gh.issues = [issue(5, "ready", assignee="someone")]  # taken since: the shared list does not show it yet
            self.assertIsNone(self.choose())
            gh.issues = [issue(6, "ready")]
            before = len(gh.sent)
            self.assertIsNone(self.choose())  # the shared list is from a moment ago and holds no work
            self.assertEqual(len(gh.sent), before)

    def test_shared_reads_wait_when_a_no_line_fixture_was_loaded_first(self):
        gh = GitHub(prs=[])
        original = gh_line.SETTINGS["gh_wait_max_seconds"]
        gh_line.SETTINGS["gh_wait_max_seconds"] = (0, *original[1:])
        try:
            with stands_for_gh(gh, gh_poll_seconds=0.01, gh_line_stale_seconds=0.05):
                client, guard, got, checked = github.Client("o/r", self.work), github.guard_for(), [], threading.Event()
                guard.trip("graphql", "secondary", time.time() + 600)
                check = github.Guard.check

                def observed_check(instance, resource=None):
                    try:
                        return check(instance, resource)
                    finally:
                        checked.set()

                def read():
                    try:
                        got.append(client.pr_links(max_age=0, allow_stale=False))
                    except Exception as exc:  # noqa: BLE001 -- capture the worker failure for the assertion below
                        got.append(exc)

                reader = threading.Thread(target=read, daemon=True)
                with patch.object(github.Guard, "check", observed_check):
                    reader.start()
                    self.assertTrue(checked.wait(2))
                    guard._update("graphql", lambda d, now: d.update(blocked_until=0))
                reader.join(5)
                self.assertFalse(reader.is_alive())
                self.assertEqual((got, gh.sent), ([{}], ["links"]))
        finally:
            gh_line.SETTINGS["gh_wait_max_seconds"] = original

    def test_processes_that_want_the_same_graphql_answer_send_it_once(self):
        gh = GitHub(prs=[], issues=[issue(1, "ready")])
        with stands_for_gh(gh, gh_line_stale_seconds=1, gh_same_read_wait_seconds=0.05, gh_poll_seconds=0.05):
            guard, got = github.guard_for(), []
            for read, wants in ((lambda c: c.pr_links(max_age=0, allow_stale=False), {}),
                                (lambda c: c.issue_dependency_counts(max_age=0), {1: 0})):
                del gh.sent[:], got[:]
                guard.trip("graphql", "secondary", time.time() + 600)
                readers = [threading.Thread(target=lambda read=read: got.append(read(github.Client("o/r", self.work))),
                                            daemon=True) for _ in range(4)]
                [t.start() for t in readers]
                time.sleep(0.6)  # all four wait now
                guard._update("graphql", lambda d, now: d.update(blocked_until=0))
                [t.join(10) for t in readers]
                self.assertEqual((got, len(gh.sent)), ([wants] * 4, 1))

    def test_retries_close_failed_shared_read_locks(self):
        client = github.Client("o/r", self.work)
        active = peak = 0

        @contextlib.contextmanager
        def unavailable(_key):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            try:
                yield False
            finally:
                active -= 1

        client._key_lock = unavailable

        def read(answered):
            for _ in range(20):
                self.assertIsNone(answered())
            return {"answer": True}

        self.assertEqual(client._query("graphql:pending", 0, read), {"answer": True})
        self.assertEqual((peak, active), (2, 0))  # the read's own place and one try at a time, however often it tries


class Claims(unittest.TestCase):
    """A real remote on this computer, with one state ref per claim."""

    def git(self, *args, cwd=None):
        env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid", GIT_COMMITTER_NAME="t",
                   GIT_COMMITTER_EMAIL="t@example.invalid", GIT_CONFIG_GLOBAL="/dev/null")
        return subprocess.run(["git", "-C", str(cwd or self.checkout), *args], env=env, capture_output=True, text=True,
                              check=True).stdout.strip()

    def setUp(self):
        root = pathlib.Path(tempfile.mkdtemp(prefix="gh731-claims-", dir=HOME))
        self.checkout = root / "checkout"
        subprocess.run(["git", "init", "-q", "--bare", str(root / "remote.git")], check=True)
        subprocess.run(["git", "init", "-q", str(self.checkout)], check=True)
        self.git("remote", "add", "origin", str(root / "remote.git"))
        self.refs, self.oids = [f"{shared_authority.CLAIM_REF_PREFIX}/pr-{n}" for n in range(1, 6)], {}
        for ref in self.refs:
            self.oids[ref] = self.commit(ref)
            self.git("push", "-q", "origin", f"{self.oids[ref]}:{ref}")
        self.store = shared_authority.GitPushRefStore(self.checkout)
        self.asked, git = [], self.store._git
        self.store._git = lambda *args, **kw: (self.asked.append(args[0]), git(*args, **kw))[1]

    def commit(self, text):
        tree = self.git("mktree", "--missing") if not text else self.git("hash-object", "-t", "tree", "-w", "/dev/null")
        return self.git("commit-tree", tree, "-m", text)

    def lists(self):
        return self.asked.count("ls-remote")

    def test_one_list_serves_a_look_over_all_claims(self):
        for _ in range(2):
            with self.store.listed(60):
                self.assertEqual({ref: self.store.read_ref(ref) for ref in self.refs}, self.oids)
                self.assertIsNone(self.store.read_ref(f"{shared_authority.CLAIM_REF_PREFIX}/pr-99"))
        self.assertEqual(self.lists(), 1)
        self.store.read_ref(self.refs[0])  # a decision reads its own claim, as before
        self.assertEqual(self.lists(), 2)

    def test_a_list_is_not_used_when_it_is_old_or_this_process_has_written_since(self):
        with self.store.listed(60):
            self.store.read_ref(self.refs[0])
            new = self.commit("a newer claim")
            self.assertTrue(self.store.compare_and_swap({self.refs[0]: (self.oids[self.refs[0]], new)}))
            self.assertEqual(self.store.read_ref(self.refs[0]), new)
        before = self.lists()
        with self.store.listed(0.01):
            time.sleep(0.05)
            self.store.read_ref(self.refs[1])
        self.assertEqual(self.lists(), before + 1)

    def test_a_list_that_cannot_be_read_is_an_error_and_not_an_absent_claim(self):
        self.git("remote", "set-url", "origin", "/nowhere/remote.git")
        with self.store.listed(60), self.assertRaises(shared_authority.RefStoreError):
            self.store.read_ref(self.refs[0])


if __name__ == "__main__":
    unittest.main()
