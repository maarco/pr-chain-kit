"""Independent, opt-in screenshot approval at the pinned UI review head."""
import hashlib
import json
import re
from pathlib import Path
from tempfile import mkdtemp

from atomic import write_json_atomic
from shared_visibility import Visibility


def _digest(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError("UI evidence must be a regular file")
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _evidence(verdict, head):
    directory = verdict.parent / "shots"
    if directory.is_symlink():
        raise ValueError("invalid UI evidence directory")
    images = {p.name: _digest(p) for p in sorted(directory.glob("*.png"))}
    if not images:
        raise ValueError("no screenshots")
    return {"head": head, "verdict_sha256": _digest(verdict), "images": images}


def missing_named_shots(verdict):
    """Return screenshot names from the verdict that are not saved at the top level of shots/."""
    lines = Path(verdict).read_text().splitlines()
    line = next((line for line in lines if re.match(r"(?i)^\s*Shots:", line)), None)
    if line is None:
        return []
    raw = line.partition(":")[2]
    names = []
    for token in raw.replace(",", " ").split():
        name = token.strip("`'\"[](){}").rstrip(".,;")
        if name.casefold() != "none" and name.casefold().endswith(".png"):
            names.append(name)
    shots = Path(verdict).parent / "shots"
    saved = {path.name for path in shots.glob("*.png") if path.is_file()}
    return [name for name in dict.fromkeys(names) if name not in saved]


def seal_evidence(verdict, head):
    """Run on the controller immediately after a clean UI review has passed."""
    path = verdict.parent / "screenshot-evidence.json"
    try:
        missing = missing_named_shots(verdict)
        if missing:
            path.unlink(missing_ok=True)
            return missing
        manifest = _evidence(verdict, head)
    except (ValueError, OSError):
        path.unlink(missing_ok=True)
        return []
    write_json_atomic(path, manifest, newline=True)
    return []


def _sealed_evidence(pc, verdict, head):
    if pc.parse_verdict(verdict) != "PASS" or not pc.has_readonly_proof(verdict.parent, head):
        return None
    if missing_named_shots(verdict):
        return None
    seal = verdict.parent / "screenshot-evidence.json"
    if seal.is_symlink() or not seal.is_file():
        return None
    manifest = _evidence(verdict, head)
    return manifest if json.loads(seal.read_text()) == manifest else None


def screenshot_decision(ctx, approval):
    pc, head = ctx.pc, ctx.head
    policy = approval["agent_screenshot_approval"]
    if ctx.dep and ctx.dep.needs_human:
        return "dependency_human"
    if not policy["enabled"] or not ctx.ui or pc.DRY:
        return "human_required"
    if pc.branch_head(pc.pr_info(ctx.pr)) != head:
        return "head_moved"
    if ctx.ui_vp is None:
        return "uncertain"
    verdict = Path(ctx.ui_vp)
    try:
        evidence = _sealed_evidence(pc, verdict, head)
        if not evidence:
            return "uncertain"
        bundle = json.dumps(evidence, sort_keys=True, separators=(",", ":")).encode()
        digest = hashlib.sha256(bundle).hexdigest()
        outdir = Path(mkdtemp(prefix="screenshot-approval-", dir=verdict.parent.parent))
        write_json_atomic(outdir / "evidence.json", evidence)
        brief = outdir / "brief.md"
        brief.write_text(pc.render("screenshot-approval.md", HEAD=head, DIGEST=digest,
                                   DIR=outdir, SHOTS=verdict.parent / "shots", CALLS=pc.CAPS["ui"]))
        result = pc.run_agent("ui", pc.resolve_cmd(policy["model"]), brief, outdir, outdir, ctx.pr,
                              allow_fallback=False, worker_read_only_paths=(verdict.parent / "shots",))
        response = outdir / "decision.json"
        approved = False
        if result["rc"] == 0 and response.is_file() and not response.is_symlink() and response.stat().st_size <= 8192:
            decision = json.loads(response.read_text())
            approved = (isinstance(decision, dict) and decision.get("head") == head
                        and decision.get("evidence_sha256") == digest and decision.get("verdict") == "PASS")
        if _sealed_evidence(pc, verdict, head) != evidence:
            return "uncertain"
    except (OSError, ValueError, UnicodeError):
        return "uncertain"
    if pc.branch_head(pc.pr_info(ctx.pr)) != head:
        return "head_moved"
    outcome = "PASS" if approved else "UNCERTAIN"
    owner = ctx.shared.owner
    event_id = "screenshot-approval-" + digest + "-" + outcome
    message = f"Screenshot approval for head {head}: {outcome}. Evidence SHA-256: {digest}."
    Visibility(owner.authority, owner.snapshot, ctx.shared.config["github"]).event(event_id, message=message)
    pc.ledger(pr=ctx.pr, stage="agent_screenshot_verdict", head=head, model=policy["model"],
              evidence_sha256=digest, verdict=outcome)
    if not approved:
        return "uncertain"
    return "approved_land" if ctx.a.land else "approved_no_land"


def publish_screenshots(owner, pr, head, shots):
    """Publish UI evidence with an atomic claim advance and a separate, immutable commit URL."""
    import os
    import re
    import stat
    import subprocess

    from shared_authority import ResourceKind, screenshot_ref_for

    record = owner.snapshot.record if owner else None
    if record is None or record.resource.kind != ResourceKind.PR or record.resource.number != pr:
        raise ValueError("screenshot publication requires ownership of this PR")
    if shots.is_symlink() or not shots.is_dir():
        raise ValueError("expected an evidence directory")
    store = owner.authority.store
    def git(*args, data=None):
        result = subprocess.run(["git", "-C", str(store.repo_path), *args], input=data, capture_output=True,
                                check=True, timeout=60)
        return result.stdout.decode().strip()

    files = sorted(shots.glob("*.png"))
    if not files:
        raise ValueError("no screenshots to publish")
    if (shots / "overflow.json").is_file():
        files.append(shots / "overflow.json")
    entries = []
    for file in files:
        if not re.fullmatch(r"[A-Za-z0-9 _.-]+", file.name):
            raise ValueError("unsupported screenshot filename")
        fd = os.open(file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ValueError("screenshot must be a regular file")
            blob = subprocess.run(["git", "-C", str(store.repo_path), "hash-object", "-w", "--stdin"],
                                  stdin=stream, capture_output=True, check=True, timeout=60).stdout.decode().strip()
        entries.append(f"100644 blob {blob}\t{file.name}\n")
    tree = git("mktree", data="".join(entries).encode())
    root = git("mktree", data=f"040000 tree {tree}\tshots\n".encode())
    ref = screenshot_ref_for(record.resource, record.generation)
    expected = store.read_ref(ref)
    if expected and git("rev-parse", expected + "^{tree}") == root:
        if not owner.authority.verify(record.resource, record.generation, record.run_id):
            raise RuntimeError("PR ownership changed before reusing screenshots")
        return expected, "shots"
    parents = ["-p", expected] if expected else []
    commit = git("-c", "user.name=PR Chain", "-c", "user.email=worker@example.invalid",
                 "commit-tree", root, *parents, data=f"Screenshot evidence for PR {pr} at {head}\n".encode())
    accepted = owner.authority.guarded_update_refs(record.resource, record.generation, record.run_id,
                                                  {ref: (expected, commit)}, operation_id=f"screenshots:{head}:{tree}")
    if not accepted:
        raise RuntimeError("screenshot publication conflicted")
    return commit, "shots"
