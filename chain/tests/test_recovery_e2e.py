"""Recovery proof for pr-chain: the real bin/pr-chain runs as child processes and recovers from its common stops.

Proven stops (flow.json end_states): WAITING-CI, RESTING and ERROR. Each stop is followed by a run that reaches the
next state. The kill scenario SIGKILLs a Docker container in the middle of a review; the next container must pick up
the same PR at the same review round and land it.

Stand-ins, all in one private folder per scenario: a fake gh first on PATH answers from STATE.json and logs every call,
notify-stub logs and exits, and each agent role is a fake command that writes its own verdict from a script file and
calls no model. The origin is a local bare repo. Every run gets its own HOME, KIT_WORK, worktree root, guard folder and
models file. Nothing reads ~/.kollab, ~/pr-chain or the real gh configuration.

Run from the repo root: python -B chain/tests/test_recovery_e2e.py   (exit 0 means every check passed)
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
import fixture_config

PR = 101
BRANCH = "fixture/101"
CHECKS = ("ci/tests", "ci/standards-check", "ci/security-scan")
CHAIN_ARGS = [
    "run", str(PR), "--land", "--no-gate", "--no-post", "--no-human",
    "--review-model", "cmd:review", "--fix-model", "cmd:fix",
]
# The shared-mode guard reads origin's host and owner/repo from its URL, so origin keeps a GitHub-looking scp-style URL.
# GIT_SSH_COMMAND points git at git-ssh-local, which serves the local bare repo; no host is contacted.
GITHUB_URL = "github.com:example-org/example-repo.git"
IMAGE = "pr-chain-recovery-proof:py314-git"
TIMEOUT = 300
POLL = 0.2
HOST_PATH = os.environ.get("PATH", "/usr/bin:/bin")
CONTAINER_PATH = "/usr/local/bin:/usr/bin:/bin"

GH_STUB = r'''#!/usr/bin/env python3
"""Stand-in gh: answers from RECOVERY_GH_STATE, logs every call, never reaches GitHub."""
import json
import os
import subprocess
import sys
from pathlib import Path

STATE = Path(os.environ["RECOVERY_GH_STATE"])
LOG = Path(os.environ["RECOVERY_GH_LOG"])


def save(data):
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    tmp.replace(STATE)


def view(data, number):
    pr = data["prs"][str(number)]
    head = subprocess.run(["git", "-C", data["origin"], "rev-parse", f"refs/heads/{pr['headRefName']}"],
                          capture_output=True, text=True, check=True).stdout.strip()
    green = lambda state: state == "SUCCESS"
    rollup = [{"__typename": "CheckRun", "name": name, "status": "COMPLETED" if green(state) else "IN_PROGRESS",
               "conclusion": "SUCCESS" if green(state) else ""} for name, state in pr["checks"].items()]
    return {"number": int(number), "title": pr["title"], "body": "", "state": pr["state"], "isDraft": False,
            "headRefName": pr["headRefName"], "headRefOid": head, "baseRefName": "main", "mergeStateStatus": "CLEAN",
            "mergeable": "MERGEABLE", "author": {"login": pr["author"]}, "isCrossRepository": False, "additions": 1,
            "deletions": 0, "files": [{"path": "feature.txt", "additions": 1, "deletions": 0}],
            "labels": [{"name": name} for name in pr["labels"]], "closingIssuesReferences": [],
            "reviewDecision": "", "updatedAt": "2026-12-21T00:00:00Z", "statusCheckRollup": rollup}


def main(argv):
    with LOG.open("a", encoding="utf-8") as log:
        log.write(json.dumps(argv) + "\n")
    data = json.loads(STATE.read_text(encoding="utf-8"))
    if argv[:2] == ["api", "user"]:
        print(data["login"] if "--jq" in argv else json.dumps({"login": data["login"]}))
        return 0
    if argv[:2] == ["pr", "view"]:
        if data.get("corrupt_views"):
            data["corrupt_views"] -= 1
            save(data)
            print("stand-in gh: body is not JSON")
            return 0
        print(json.dumps(view(data, argv[2])))
        return 0
    if argv[:2] == ["pr", "list"]:
        print(json.dumps([view(data, number) for number in data["prs"]]))
        return 0
    if argv[:2] == ["pr", "edit"]:
        labels = data["prs"][argv[2]]["labels"]
        for flag, value in zip(argv, argv[1:]):
            if flag == "--add-label" and value not in labels:
                labels.append(value)
            elif flag == "--remove-label" and value in labels:
                labels.remove(value)
    elif argv[:2] == ["pr", "merge"]:
        data["prs"][argv[2]]["state"] = "MERGED"
        data.setdefault("merges", []).append(int(argv[2]))
    elif argv[:2] == ["pr", "review"]:
        data.setdefault("approvals", []).append(int(argv[2]))
    elif argv[:2] == ["pr", "comment"]:
        data.setdefault("comments", []).append(int(argv[2]))
    elif "list" in argv:
        print("[]")
        return 0
    else:
        print(f"stand-in gh has no answer for: {' '.join(argv)}", file=sys.stderr)
        return 2
    save(data)
    return 0


sys.exit(main(sys.argv[1:]))
'''

AGENT_STUB = r'''#!/usr/bin/env python3
"""Stand-in agent for one role. Calls no model: it writes its own verdict, or commits one file, from a script file.

Usage: fake_agent.py ROLE BRIEF. script-ROLE.txt holds words, one consumed per call; an empty script takes the default.
calls.jsonl logs every call. While block-ROLE exists the call holds (it writes started-ROLE, then polls for
release-ROLE); the test kills the container there.
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ME = Path(__file__).resolve().parent
ROLE = sys.argv[1]
OUT = Path(sys.argv[2]).resolve().parent


def git(*args):
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout.strip()


def next_word(default):
    script = ME / f"script-{ROLE}.txt"
    words = script.read_text().split() if script.exists() else []
    if not words:
        return default
    script.write_text("\n".join(words[1:]) + "\n")
    return words[0]


with (ME / "calls.jsonl").open("a") as log:
    log.write(json.dumps({"role": ROLE, "pid": os.getpid(), "cwd": os.getcwd(), "out": str(OUT)}) + "\n")
if (ME / f"block-{ROLE}").exists():
    (ME / f"block-{ROLE}").unlink()
    (ME / f"started-{ROLE}").write_text(str(os.getpid()))
    deadline = time.time() + 180
    while not (ME / f"release-{ROLE}").exists():
        if time.time() > deadline:
            sys.exit(3)
        time.sleep(0.2)
if ROLE == "review":
    verdict = next_word("PASS")
    lines = [verdict, f"head {git('rev-parse', 'HEAD')}"]
    if verdict == "FAIL":
        lines.append("- [major] the stand-in reviewer asks for one change")
    (OUT / "verdict.md").write_text("\n".join(lines) + "\n")
elif ROLE == "fix" and next_word("nothing") == "commit":
    (Path.cwd() / "fixed.txt").write_text("stand-in fix\n")
    git("add", "fixed.txt")
    git("commit", "-q", "-m", "fix: stand-in fixer")
sys.exit(0)
'''

NOTIFY_STUB = '#!/bin/sh\necho "$*" >> "$RECOVERY_NOTIFY_LOG"\n'

SSH_STUB = r'''#!/usr/bin/env python3
"""Stand-in ssh for the origin URL: git runs this instead of ssh, and it serves the local bare origin."""
import os
import sys

service = sys.argv[-1].split()[0].removeprefix("git-")  # git-upload-pack or git-receive-pack, from git's request
os.execvp("git", ["git", service, os.environ["RECOVERY_ORIGIN"]])
'''


def expect(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def say(message: str) -> None:
    print(f"ok: {message}", flush=True)


def tail(proc: subprocess.CompletedProcess) -> str:
    text = (proc.stdout or "") + (proc.stderr or "")
    return "\n".join(f"| {line}" for line in text.splitlines()[-25:])


def wait_for(path: Path, proc: subprocess.Popen, what: str) -> None:
    deadline = time.monotonic() + TIMEOUT
    while not path.exists():
        expect(proc.poll() is None, f"the container exited before {what}")
        expect(time.monotonic() < deadline, f"timed out waiting for {what}")
        time.sleep(POLL)


class Sandbox:
    """One scenario's private folder. Every path a run touches sits inside it, at the same absolute path in Docker."""

    def __init__(self, label: str) -> None:
        self.root = Path(tempfile.mkdtemp(prefix=f"pr-chain-recovery-{label}-")).resolve()
        self.last: subprocess.CompletedProcess | None = None  # the most recent real run, shown when a check fails
        self.home, self.bin, self.agent = (self.root / name for name in ("home", "bin", "agent"))
        self.work, self.wt, self.lanes, self.guard = (self.root / name for name in ("work", "wt", "lanes", "guard"))
        for folder in (self.home, self.bin, self.agent, self.work, self.wt, self.lanes, self.guard):
            folder.mkdir()
        self.origin, self.checkout = self.root / "origin.git", self.root / "checkout"
        self.gh_state, self.gh_log = self.root / "gh-state.json", self.root / "gh-calls.jsonl"
        self.notify_log = self.root / "notify.log"
        self.gitconfig = self.home / ".gitconfig"
        self.gitconfig.write_text("[user]\n\tname = fixture\n\temail = fixture@example.invalid\n"
                                  "[safe]\n\tdirectory = *\n", encoding="utf-8")
        self._stubs()
        self._repos()
        settings = json.loads((HERE / "test-settings.json").read_text(encoding="utf-8"))
        settings["repo"]["checkout"] = str(self.checkout)
        settings["paths"] = {"work": str(self.work), "worktree_root": str(self.wt), "lane_root": str(self.lanes)}
        settings["notify"] = {"command": "notify-stub"}
        self.config = fixture_config.make(settings)
        self.config_dir = Path(self.config).parent
        models_file = self.config_dir / "models.json"  # the program reads its named commands from this file
        models = json.loads(models_file.read_text(encoding="utf-8"))
        agent = f"python3 -B {self.agent / 'fake_agent.py'}"
        models["commands"].update({"review": f"{agent} review <brief.md>", "fix": f"{agent} fix <brief.md>"})
        models_file.write_text(json.dumps(models, indent=2), encoding="utf-8")
        # The workflow stays as shipped: the start must lead to shared selection, which the validator enforces.
        workflow_file = self.config_dir / "workflow.json"
        workflow = json.loads(workflow_file.read_text(encoding="utf-8"))
        workflow_file.write_text(json.dumps(workflow, indent=2), encoding="utf-8")
        self.gh_write({"login": "bot", "origin": str(self.origin), "corrupt_views": 0, "prs": {str(PR): {
            "title": "fixture change", "state": "OPEN", "author": "owner", "headRefName": BRANCH, "labels": [],
            "checks": {name: "PENDING" for name in CHECKS}}}})

    def _stubs(self) -> None:
        for name, source in (("gh", GH_STUB), ("fake_agent.py", AGENT_STUB), ("notify-stub", NOTIFY_STUB),
                             ("git-ssh-local", SSH_STUB)):
            target = self.bin / name if name != "fake_agent.py" else self.agent / name
            target.write_text(source, encoding="utf-8")
            target.chmod(0o755)

    def git(self, *args: str, repo: Path | None = None) -> str:
        cmd = ["git", *(["-C", str(repo)] if repo else []), *args]
        env = {"PATH": HOST_PATH, "HOME": str(self.home), "LANG": "C.UTF-8", "GIT_CONFIG_GLOBAL": str(self.gitconfig),
               "GIT_CONFIG_NOSYSTEM": "1"}
        return subprocess.run(cmd, env=env, capture_output=True, text=True, check=True, cwd=self.root).stdout.strip()

    def _repos(self) -> None:
        self.git("init", "-q", "--bare", "-b", "main", str(self.origin))
        seed = self.root / "seed"
        self.git("init", "-q", "-b", "main", str(seed))
        (seed / "README.md").write_text("fixture repo\n", encoding="utf-8")
        self.git("add", "README.md", repo=seed)
        self.git("commit", "-q", "-m", "docs: fixture main", repo=seed)
        self.git("push", "-q", str(self.origin), "main", repo=seed)
        self.git("checkout", "-q", "-b", BRANCH, repo=seed)
        (seed / "feature.txt").write_text("feature\n", encoding="utf-8")
        self.git("add", "feature.txt", repo=seed)
        self.git("commit", "-q", "-m", "feat: fixture change", repo=seed)
        self.git("push", "-q", str(self.origin), BRANCH, repo=seed)
        self.git("clone", "-q", str(self.origin), str(self.checkout))
        self.git("remote", "set-url", "origin", GITHUB_URL, repo=self.checkout)  # shared mode wants a GitHub origin

    def env(self, path: str) -> dict:
        return {"PATH": path, "HOME": str(self.home), "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1",
                "GIT_CONFIG_GLOBAL": str(self.gitconfig), "GIT_CONFIG_NOSYSTEM": "1", "GH_TOKEN": "not-a-token",
                "PR_CHAIN_CONFIG": self.config,
                "KIT_WORK": str(self.work), "PR_CHAIN_WT_ROOT": str(self.wt), "PR_CHAIN_STATE_DIR": str(self.guard),
                "RECOVERY_GH_STATE": str(self.gh_state), "RECOVERY_GH_LOG": str(self.gh_log),
                "RECOVERY_NOTIFY_LOG": str(self.notify_log), "RECOVERY_ORIGIN": str(self.origin),
                "GIT_SSH_COMMAND": str(self.bin / "git-ssh-local")}

    def run_host(self) -> subprocess.CompletedProcess:
        """One real run as a child process on this host."""
        cmd = [sys.executable, "-B", str(ROOT / "bin" / "pr-chain"), *CHAIN_ARGS]
        self.last = subprocess.run(cmd, cwd=self.root, env=self.env(f"{self.bin}{os.pathsep}{HOST_PATH}"),
                                   capture_output=True, text=True, timeout=TIMEOUT, check=False)
        return self.last

    def docker_cmd(self, name: str) -> list[str]:
        """One real run inside a fresh container: repo read-only, this sandbox and its config folder read-write."""
        mounts = ["-v", f"{ROOT}:{ROOT}:ro", "-v", f"{self.root}:{self.root}", "-v", f"{self.config_dir}:{self.config_dir}"]
        env = [arg for key, value in self.env(f"{self.bin}:{CONTAINER_PATH}").items() for arg in ("-e", f"{key}={value}")]
        return ["docker", "run", "--rm", "--name", name, "--network", "none",
                "--user", f"{os.getuid()}:{os.getgid()}", *mounts, *env, "-w", str(self.root),
                IMAGE, "python3", "-B", str(ROOT / "bin" / "pr-chain"), *CHAIN_ARGS]

    def start_docker(self, name: str) -> subprocess.Popen:
        log = (self.root / f"{name}.log").open("w", encoding="utf-8")
        return subprocess.Popen(self.docker_cmd(name), stdout=log, stderr=subprocess.STDOUT)

    def gh_read(self) -> dict:
        return json.loads(self.gh_state.read_text(encoding="utf-8"))

    def gh_write(self, data: dict) -> None:
        self.gh_state.write_text(json.dumps(data, indent=1), encoding="utf-8")

    def gh_update(self, *, checks: str | None = None, corrupt_views: int | None = None) -> None:
        data = self.gh_read()
        if checks is not None:
            data["prs"][str(PR)]["checks"] = {name: checks for name in CHECKS}
        if corrupt_views is not None:
            data["corrupt_views"] = corrupt_views
        self.gh_write(data)

    def merges(self) -> list:
        return self.gh_read().get("merges", [])

    def labels(self) -> list:
        return self.gh_read()["prs"][str(PR)]["labels"]

    def state_file(self) -> Path:
        return self.work / "prs" / str(PR) / "STATE.json"

    def state(self) -> dict:
        return json.loads(self.state_file().read_text(encoding="utf-8"))

    def set_state(self, **changes) -> None:
        data = self.state()
        data.update(changes)
        self.state_file().write_text(json.dumps(data, indent=1), encoding="utf-8")

    def round_verdict(self, folder: str) -> Path:
        return self.work / "prs" / str(PR) / folder / "verdict.md"

    def script(self, role: str, *words: str) -> None:
        (self.agent / f"script-{role}.txt").write_text("\n".join(words) + "\n", encoding="utf-8")

    def calls(self, role: str) -> list:
        path = self.agent / "calls.jsonl"
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []
        return [row for row in rows if row["role"] == role]

    def hold(self, role: str) -> None:
        (self.agent / f"block-{role}").touch()

    def marker(self, name: str) -> Path:
        return self.agent / name

    def head(self) -> str:
        return self.git("rev-parse", f"refs/heads/{BRANCH}", repo=self.origin)

    def close(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)


def waiting_ci_then_land(sb: Sandbox) -> None:
    """WAITING-CI: run 1 stops while ci/tests is pending; run 2, after the checks go green, lands the PR."""
    sb.gh_update(checks="PENDING")
    first = sb.run_host()
    st = sb.state()
    expect(st.get("status") == "WAITING-CI", f"run 1 ended {st.get('status')!r}, want WAITING-CI\n{tail(first)}")
    expect(not sb.merges(), "run 1 merged the PR while its checks were pending")
    say("WAITING-CI: run 1 stopped at WAITING-CI with ci/tests pending and recorded no merge")
    sb.gh_update(checks="SUCCESS")
    second = sb.run_host()
    st = sb.state()
    expect(st.get("status") == "MERGED", f"run 2 ended {st.get('status')!r}, want MERGED\n{tail(second)}")
    expect(sb.merges() == [PR], f"gh merge calls: {sb.merges()}, want [{PR}]")
    say("WAITING-CI: run 2 (checks green) landed PR 101: stand-in gh recorded the merge, STATE.json is MERGED")


def error_then_retry(sb: Sandbox) -> None:
    """ERROR: run 1 hits a non-JSON gh answer (a script exception); run 2 retries at the same head and lands."""
    sb.gh_update(checks="SUCCESS", corrupt_views=1)
    head_before = sb.head()
    first = sb.run_host()
    st = sb.state()
    expect(st.get("status") == "ERROR", f"run 1 ended {st.get('status')!r}, want ERROR\n{tail(first)}")
    say(f"ERROR: run 1 ended ERROR on a non-JSON gh answer ({str(st.get('why', ''))[:70]})")
    second = sb.run_host()
    st = sb.state()
    expect(st.get("status") == "MERGED", f"run 2 ended {st.get('status')!r}, want MERGED\n{tail(second)}")
    expect(sb.head() == head_before, "run 2 moved the PR head; a retry at the same head must not")
    expect(sb.merges() == [PR], f"gh merge calls: {sb.merges()}, want [{PR}]")
    say("ERROR: run 2 retried at the same head and landed PR 101")


def resting_then_continue(sb: Sandbox) -> None:
    """RESTING: run 1's review FAILs and the fixer changes nothing; run 2, after the rest clears, fixes and lands."""
    sb.gh_update(checks="SUCCESS")
    sb.script("review", "FAIL")
    sb.script("fix", "nothing")
    first = sb.run_host()
    st = sb.state()
    expect(st.get("status") == "RESTING", f"run 1 ended {st.get('status')!r}, want RESTING\n{tail(first)}")
    expect("chain/resting" in sb.labels(), f"labels after RESTING: {sb.labels()}")
    expect(float(st.get("rest_until") or 0) > time.time(), "rest_until is not in the future; nothing to clear")
    say("RESTING: run 1 ended RESTING with label chain/resting and a future rest_until")
    sb.set_state(rest_until=0)  # the back-off has cleared; the head did not move
    sb.script("fix", "commit")
    second = sb.run_host()
    st = sb.state()
    expect(st.get("status") == "MERGED", f"run 2 ended {st.get('status')!r}, want MERGED\n{tail(second)}")
    expect(sb.merges() == [PR], f"gh merge calls: {sb.merges()}, want [{PR}]")
    say("RESTING: run 2 (rest cleared) reran the fixer, which committed, re-reviewed and landed PR 101")


def kill_mid_review_then_pickup(sb: Sandbox) -> None:
    """Kill: a container is SIGKILLed while the review agent holds PR 101 round 1; a second container picks it up."""
    sb.gh_update(checks="PENDING")
    sb.run_host()
    expect(sb.state().get("status") == "WAITING-CI", f"run 1 ended {sb.state().get('status')!r}, want WAITING-CI")
    sb.gh_update(checks="SUCCESS")
    sb.hold("review")
    victim_name = f"recovery-kill-{uuid.uuid4().hex[:10]}"
    victim = sb.start_docker(victim_name)
    try:
        wait_for(sb.marker("started-review"), victim, "the review agent to start in the container")
        subprocess.run(["docker", "kill", victim_name], check=True, capture_output=True, text=True)
        rc = victim.wait(timeout=TIMEOUT)
    finally:
        subprocess.run(["docker", "kill", victim_name], capture_output=True, text=True, check=False)
        victim.wait(timeout=TIMEOUT)
    expect(rc != 0, f"the killed container exited {rc}, want a non-zero kill status")
    expect(not sb.merges(), "PR merged inside the killed run")
    expect(not sb.round_verdict("r1-review").exists(), "the killed review had already written its verdict")
    say(f"kill: container {victim_name} SIGKILLed mid-review (exit {rc}), no verdict written for PR 101 round 1")
    pickup_name = f"recovery-pickup-{uuid.uuid4().hex[:10]}"
    pickup = subprocess.run(sb.docker_cmd(pickup_name), capture_output=True, text=True, timeout=TIMEOUT, check=False)
    st = sb.state()
    expect(st.get("status") == "MERGED", f"pickup run ended {st.get('status')!r}, want MERGED\n{tail(pickup)}")
    # Pickup proof: the review agent ran twice. Both calls wrote into the same PR 101 round 1 folder, which
    # shows the second container continued the interrupted round instead of starting a new one or another PR.
    reviews = sb.calls("review")
    expect(len(reviews) == 2, f"review agent ran {len(reviews)} times, want 2 (killed call, then pickup)")
    expect(reviews[0]["out"] == reviews[1]["out"], f"pickup used another round folder: {reviews}")
    expect(reviews[1]["out"].endswith(f"/prs/{PR}/r1-review"), f"pickup round folder: {reviews[1]['out']}")
    expect(reviews[0]["pid"] != reviews[1]["pid"], "the pickup did not run in a new process")
    expect(sb.round_verdict("r1-review").read_text(encoding="utf-8").splitlines()[0] == "PASS",
           "pickup did not write PASS for round 1")
    expect(sb.merges() == [PR], f"gh merge calls: {sb.merges()}, want [{PR}]")
    say("kill: container 2 picked PR 101 up at review round 1 (same folder as the killed call) and landed it")


def ensure_image() -> None:
    """python:3.14-slim plus git. The slim image has no git, and the chain runs git in every stage."""
    if subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True, check=False).returncode == 0:
        return
    context = Path(tempfile.mkdtemp(prefix="pr-chain-recovery-image-"))
    (context / "Dockerfile").write_text(
        "FROM python:3.14-slim\n"
        "RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*\n",
        encoding="utf-8")
    try:
        subprocess.run(["docker", "build", "-q", "-t", IMAGE, str(context)], check=True, capture_output=True,
                       text=True, timeout=TIMEOUT)
    finally:
        shutil.rmtree(context, ignore_errors=True)


def run_scenario(label: str, scenario) -> bool:
    sb = Sandbox(label.lower().replace(" ", "-"))
    try:
        scenario(sb)
    except (AssertionError, subprocess.SubprocessError, OSError) as exc:
        print(f"FAIL {label}: {exc}", flush=True)
        if sb.last is not None:
            print(f"last run exit {sb.last.returncode}, output tail:\n{tail(sb.last)}", flush=True)
        print(f"kept for inspection: {sb.root}", flush=True)
        return False
    sb.close()
    return True


def kill_scenario() -> bool:
    if shutil.which("docker") is None:
        if sys.platform == "darwin":
            print("skip kill: docker is not installed on this macOS host", flush=True)
            return True
        print("FAIL kill: docker is missing on a non-macOS host", flush=True)
        return False
    if subprocess.run(["docker", "info"], capture_output=True, check=False).returncode != 0:
        print("FAIL kill: docker is installed but its daemon does not answer", flush=True)
        return False
    try:
        ensure_image()
    except (subprocess.SubprocessError, OSError) as exc:
        print(f"FAIL kill: could not build {IMAGE}: {exc}", flush=True)
        return False
    return run_scenario("KILL", kill_mid_review_then_pickup)


SCENARIOS = {
    "waiting-ci": ("WAITING-CI", waiting_ci_then_land),
    "resting": ("RESTING", resting_then_continue),
    "error": ("ERROR", error_then_retry),
}


def main() -> int:
    wanted = {arg.lower() for arg in sys.argv[1:]} or {*SCENARIOS, "kill"}
    results = [run_scenario(*SCENARIOS[name]) for name in SCENARIOS if name in wanted]
    if "kill" in wanted:
        results.append(kill_scenario())
    if all(results):
        print("recovery proof: every check passed")
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
