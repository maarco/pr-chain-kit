#!/usr/bin/env python3
"""Plan and prepare the nightly release (.github/workflows/nightly.yml). Stdlib only.

  python3 chain/nightly_release.py plan      prints JSON: skip, why, version, tag, base, notes
  python3 chain/nightly_release.py prepare   also writes the version into pr_chain_kit/__init__.py and the notes to
                                             notes.md; the workflow commits that as a release commit and tags it

The workflow cannot push to the protected main branch, so a release is a commit on top of main that only bumps the
version, and main keeps its version line. The window of a release is therefore the commit it was cut from (the release
commit's parent) up to main's HEAD, and its notes are the changes/*.md fragments added in that window.

Version: one patch step past the newest vX.Y.Z tag, unless chain/migrations.json declares a newer release (a planned
minor or breaking release with its migration notes); then that version.
"""
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TAG = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")
KINDS = {"breaking": "Breaking", "added": "Added", "changed": "Changed", "fixed": "Fixed", "safety": "Safety"}
NIGHTLY_RELEASE_TRAILER = "Pr-Chain-Release: nightly"


def git(*args, root=ROOT):
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout.strip()


def latest_tag(root=ROOT):
    tags = [t for t in git("tag", "--list", "v*.*.*", root=root).split() if TAG.match(t)]
    return max(tags, key=lambda t: tuple(map(int, TAG.match(t).groups())), default="")


def tag_created_at(tag, root=ROOT):
    # Lightweight tags have no embedded timestamp; scheduled workflows supply the release publication time.
    published_at = os.environ.get("PR_CHAIN_RELEASE_PUBLISHED_AT", "")
    if published_at:
        try:
            return int(published_at)
        except ValueError:
            return int(datetime.fromisoformat(published_at).timestamp())
    has_local_tag_time = os.environ.get("PR_CHAIN_RELEASE_METADATA_LOADED") != "1"
    is_lightweight_tag = git("cat-file", "-t", tag, root=root) == "commit"
    if has_local_tag_time and is_lightweight_tag:
        ref_path = Path(git("rev-parse", "--git-path", f"refs/tags/{tag}", root=root))
        if not ref_path.is_absolute():
            ref_path = root / ref_path
        try:
            return int(ref_path.stat().st_mtime)
        except OSError:
            pass
    return int(git("for-each-ref", "--format=%(creatordate:unix)", f"refs/tags/{tag}", root=root))


def is_nightly_release(tag, root=ROOT):
    message = git("log", "-1", "--format=%B", tag + "^{commit}", root=root)
    return NIGHTLY_RELEASE_TRAILER in message.splitlines()


def base_of(tag, root=ROOT):
    """The main commit a release was cut from: a nightly's release commit sits one commit past it."""
    if not tag:
        return ""
    commit = tag + "^{commit}"
    base = commit + "^" if is_nightly_release(tag, root) else commit
    return git("rev-parse", base, root=root)


def next_version(tag, root=ROOT):
    cur = tuple(map(int, TAG.match(tag).groups())) if tag else (0, 0, 0)
    try:
        declared = json.loads((root / "chain" / "migrations.json").read_text()).get("releases") or []
    except (OSError, ValueError):
        declared = []
    found = [re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", str(r.get("version", ""))) for r in declared if isinstance(r, dict)]
    major, minor, patch = max([(cur[0], cur[1], cur[2] + 1)] + [tuple(map(int, m.groups())) for m in found if m])
    return f"{major}.{minor}.{patch}"


def notes(base, root=ROOT):
    added = git("diff", "--diff-filter=A", "--name-only", f"{base}..HEAD", "--", "changes/", root=root).split() if base else []
    by_kind = {}
    for f in sorted(added):
        kind = f.rsplit(".", 2)[-2] if f.count(".") >= 2 else ""
        text = (root / f).read_text().strip() if (root / f).is_file() else ""
        if text:
            text = text if text.startswith("- ") else "- " + text  # some fragments were filed without the list dash
            by_kind.setdefault(KINDS.get(kind, "Other"), []).append(text)
    order = [*KINDS.values(), "Other"]
    out = [f"### {k}\n" + "\n".join(by_kind[k]) for k in order if k in by_kind]
    return "\n\n".join(out) + "\n" if out else "No release notes were filed for this window.\n"


def plan(root=ROOT, event_name=None):
    tag = latest_tag(root)
    base = base_of(tag, root)
    head = git("rev-parse", "HEAD", root=root)
    if base and git("rev-list", "--count", f"{base}..{head}", root=root) == "0":
        return {"skip": True, "why": f"nothing merged since {tag}", "tag": tag, "base": base}
    event_name = event_name or os.environ.get("GITHUB_EVENT_NAME", "")
    if event_name == "schedule" and tag:
        released_at = tag_created_at(tag, root)
        if time.time() - released_at < 12 * 60 * 60:
            return {"skip": True, "why": f"newest release {tag} is less than 12 hours old", "tag": tag, "base": base}
    version = next_version(tag, root)
    return {
        "skip": False,
        "why": "",
        "version": version,
        "tag": "v" + version,
        "previous": tag,
        "base": base,
        "head": head,
        "date": time.strftime("%Y-%m-%d", time.gmtime()),
        "notes": notes(base, root),
    }


def prepare(root=ROOT):
    p = plan(root)
    if p["skip"]:
        return p
    init = root / "pr_chain_kit" / "__init__.py"
    text, n = re.subn(r'__version__ = "[^"]*"', f'__version__ = "{p["version"]}"', init.read_text())
    if n != 1:
        raise SystemExit("pr_chain_kit/__init__.py has no single __version__ line")
    init.write_text(text)
    since = f"Changes since {p['previous']}." if p["previous"] else "First release."
    (root / "notes.md").write_text(f"Nightly release {p['tag']} ({p['date']}). {since}\n\n{p['notes']}")
    return p


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "plan"
    if cmd not in ("plan", "prepare"):
        raise SystemExit("usage: nightly_release.py plan|prepare")
    print(json.dumps(plan() if cmd == "plan" else prepare(), indent=1))
