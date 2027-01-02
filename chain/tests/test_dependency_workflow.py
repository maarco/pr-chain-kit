"""Dependency-bot PR workflow, unfixable metadata fast-stop, and DoD exemptions (#186).

Pure local stubs only: no gh, no network, no real git push.
"""
from __future__ import annotations
import fixture_config  # noqa: E402,I001

import importlib.machinery
import importlib.util
import json
import multiprocessing
import os
import pathlib
import shutil
import sys
import tempfile
import time
import types

ROOT = pathlib.Path(__file__).resolve().parents[2]


def _load_dependencies():
    chain_dir = str(ROOT / "chain")
    if chain_dir not in sys.path:
        sys.path.insert(0, chain_dir)
    import dependencies

    return dependencies


def _load_config_module():
    chain_dir = str(ROOT / "chain")
    if chain_dir not in sys.path:
        sys.path.insert(0, chain_dir)
    import config

    return config


def _load_pr_gates_dod():
    path = ROOT / "starter-pack/scripts/pr_gates_dod.py"
    spec = importlib.util.spec_from_file_location("starter_pr_gates_dod_test", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    __import__("gh_legacy").offline()  # no test reaches the real gh (#353)
    return mod


def _load_pr_chain(work_root: pathlib.Path, cfg_path: pathlib.Path | None = None):
    os.environ["PR_CHAIN_CONFIG"] = str(cfg_path or fixture_config.path())
    os.environ["KIT_WORK"] = str(work_root / "work")
    os.environ["PR_CHAIN_WT_ROOT"] = str(work_root / "wt")
    cfg_mod = _load_config_module()
    cfg_mod.CONFIGURED = False
    loader = importlib.machinery.SourceFileLoader("prchain_dep_test", str(ROOT / "bin/pr-chain"))
    spec = importlib.util.spec_from_loader("prchain_dep_test", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    __import__("gh_legacy").offline()  # no test reaches the real gh (#353)
    mod.WORK = work_root / "work"
    mod.WT_ROOT = work_root / "wt"
    mod.STOPFILE = mod.WORK / "STOP"
    return mod


def _load_board(work_root: pathlib.Path, cfg_path: pathlib.Path | None = None):
    os.environ["PR_CHAIN_CONFIG"] = str(cfg_path or fixture_config.path())
    os.environ["KIT_WORK"] = str(work_root / "work")
    cfg_mod = _load_config_module()
    cfg_mod.CONFIGURED = False
    loader = importlib.machinery.SourceFileLoader("board_dep_test", str(ROOT / "bin/pr-chain-board"))
    spec = importlib.util.spec_from_loader("board_dep_test", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    __import__("gh_legacy").offline()  # no test reaches the real gh (#353)
    mod.WORK = work_root / "work"
    mod.GH_CACHE_FILE = mod.WORK / "board-gh-cache.json"
    mod.LITELLM_FILE = mod.WORK / "litellm-rates.json"
    mod.refresh_pick = lambda: None
    mod.table_fetch = lambda: None
    mod.table.update(loaded=True, at=time.time(), tried=time.time())
    return mod


def test_dependency_classification_and_semver() -> None:
    deps = _load_dependencies()
    cfg = types.SimpleNamespace(
        dep_authors=("dependabot[bot]", "app/dependabot", "renovate[bot]"),
        dep_land_policy="major_human",
        dep_human_paths_re=r"(\.github/workflows/|Cargo\.(?:toml|lock)$|Dockerfile)",
    )

    assert deps.normalize_login("app/dependabot") == "dependabot[bot]"
    assert deps.normalize_login("Dependabot[bot]") == "dependabot[bot]"
    assert deps.normalize_login("app/renovate") == "renovate[bot]"
    assert deps.normalize_login("maarco") == "maarco"

    # Non-bot PR is not classified as a dependency PR.
    human = deps.classify_dependency_pr(
        {"author": {"login": "maarco"}, "title": "chore(deps): bump redis from 6.4.0 to 8.1.0", "body": "", "files": []},
        cfg,
    )
    assert not human.is_dep and not human.needs_human

    # Major bump (replay kollab#1529) requires human approval under major_human.
    major = deps.classify_dependency_pr(
        {
            "author": {"login": "app/dependabot"},
            "title": "chore(deps): bump redis from 6.4.0 to 8.1.0 in /scripts/relay",
            "body": "Bumps [redis](https://github.com/redis/redis-py) from 6.4.0 to 8.1.0.",
            "headRefName": "dependabot/pip/scripts/relay/redis-8.1.0",
            "files": [{"path": "scripts/relay/requirements.in"}, {"path": "scripts/relay/requirements.txt"}],
        },
        cfg,
    )
    assert major.is_dep and major.bump == "major" and major.needs_human, major
    assert ("redis", "6.4.0", "8.1.0") in major.packages, major.packages

    # Major GitHub Action bump (single integer version 4 -> 7) + workflow path.
    gh_action = deps.classify_dependency_pr(
        {
            "author": {"login": "dependabot[bot]"},
            "title": "ci(deps): bump actions/setup-node from 4 to 7",
            "body": "Bumps actions/setup-node from 4 to 7.",
            "headRefName": "dependabot/github_actions/actions/setup-node-7",
            "files": [{"path": ".github/workflows/ci.yml"}],
        },
        cfg,
    )
    assert gh_action.is_dep and gh_action.bump == "major" and gh_action.needs_human, gh_action

    # Grouped minor/patch bump auto-lands under major_human.
    patch_group = deps.classify_dependency_pr(
        {
            "author": {"login": "app/dependabot"},
            "title": "chore(deps): bump the pip-minor-patch group across 2 directories with 1 update",
            "body": "Updates `aiohttp` from 3.14.4 to 3.14.5\n",
            "headRefName": "dependabot/pip/pip-minor-patch-abc",
            "files": [{"path": "scripts/relay/requirements.txt"}],
        },
        cfg,
    )
    assert patch_group.is_dep and patch_group.bump == "patch" and not patch_group.needs_human, patch_group

    # Grouped PR that contains a hidden major update in its body still holds for human review.
    hidden_major = deps.classify_dependency_pr(
        {
            "author": {"login": "app/dependabot"},
            "title": "chore(deps): bump the pip-minor-patch group with 2 updates",
            "body": "Updates `aiohttp` from 3.14.4 to 3.14.5\nUpdates `pydantic` from 1.10.0 to 2.9.0\n",
            "headRefName": "dependabot/pip/group-1",
            "files": [{"path": "pyproject.toml"}],
        },
        cfg,
    )
    assert hidden_major.is_dep and hidden_major.bump == "major" and hidden_major.needs_human, hidden_major

    # Minor bump touching a sensitive path (human_paths_regex) still requires human approval.
    workflow_minor = deps.classify_dependency_pr(
        {
            "author": {"login": "app/dependabot"},
            "title": "ci(deps): bump actions/checkout from 4.1.0 to 4.2.0",
            "body": "Bumps actions/checkout from 4.1.0 to 4.2.0.",
            "files": [{"path": ".github/workflows/ci.yml"}],
        },
        cfg,
    )
    assert workflow_minor.is_dep and workflow_minor.bump == "minor" and workflow_minor.needs_human, workflow_minor
    assert "path" in workflow_minor.human_reason.lower(), workflow_minor.human_reason

    # Unparseable version change fails safe to human approval under major_human.
    unknown = deps.classify_dependency_pr(
        {
            "author": {"login": "renovate[bot]"},
            "title": "chore(deps): update dependency tooling",
            "body": "Updates lockfile metadata.",
            "files": [{"path": "uv.lock"}],
        },
        cfg,
    )
    assert unknown.is_dep and unknown.bump == "unknown" and unknown.needs_human, unknown

    # Digest/SHA pin bump auto-lands under major_human.
    digest = deps.classify_dependency_pr(
        {
            "author": {"login": "app/dependabot"},
            "title": "chore(deps): bump foo from `a1b2c3d` to `e4f5678`",
            "body": "Bumps foo from `a1b2c3d` to `e4f5678`.",
            "files": [{"path": "requirements.txt"}],
        },
        cfg,
    )
    assert digest.is_dep and digest.bump == "digest" and not digest.needs_human, digest

    # land_policy = "auto" auto-lands majors (when no human_paths_regex matches); "always_human" holds patches.
    auto_cfg = types.SimpleNamespace(dep_authors=("dependabot[bot]",), dep_land_policy="auto", dep_human_paths_re="")
    assert not deps.classify_dependency_pr(
        {"author": {"login": "app/dependabot"}, "title": "chore(deps): bump redis from 6.4.0 to 8.1.0", "body": "", "files": []},
        auto_cfg,
    ).needs_human
    always_cfg = types.SimpleNamespace(dep_authors=("dependabot[bot]",), dep_land_policy="always_human", dep_human_paths_re="")
    assert deps.classify_dependency_pr(
        {"author": {"login": "app/dependabot"}, "title": "chore(deps): bump aiohttp from 3.14.4 to 3.14.5", "body": "", "files": []},
        always_cfg,
    ).needs_human

    # Guidance tells reviewers/fixers not to fail on missing linked issue or add self-refs.
    guide = deps.dependency_pr_guidance(major, {"number": 1529, "title": "chore(deps): bump redis from 6.4.0 to 8.1.0"})
    assert "No linked issue" in guide or "linked issue" in guide.lower()
    assert "Refs #1529" in guide and "breaking" in guide.lower()


def test_dependency_downgrades_hold_for_human() -> None:
    deps = _load_dependencies()
    cfg = types.SimpleNamespace(
        dep_authors=("dependabot[bot]",),
        dep_land_policy="major_human",
        dep_human_paths_re="",
    )
    downgrade = deps.classify_dependency_pr(
        {
            "author": {"login": "dependabot[bot]"},
            "title": "chore(deps): bump example from 3.2.0 to 3.1.0",
            "body": "Bumps example from 3.2.0 to 3.1.0.",
            "files": [{"path": "requirements.txt"}],
        },
        cfg,
    )
    assert downgrade.is_dep and downgrade.bump == "unknown" and downgrade.needs_human, downgrade


def test_prerelease_and_malformed_versions_hold_for_human() -> None:
    deps = _load_dependencies()
    cfg = types.SimpleNamespace(
        dep_authors=("dependabot[bot]",),
        dep_land_policy="major_human",
        dep_human_paths_re="",
    )
    for old, new in (
        ("3.2.0", "3.2.0-beta.1"),
        ("3.2.0-rc.1", "3.2.0"),
        ("3.2.0+build.4", "3.2.0+build.3"),
        ("3.2.0.1", "3.2.0"),
    ):
        result = deps.classify_dependency_pr(
            {
                "author": {"login": "dependabot[bot]"},
                "title": f"Bump example from {old} to {new}",
                "body": "",
                "files": [],
            },
            cfg,
        )
        assert result.bump == "unknown", (old, new, result)
        assert result.needs_human, (old, new, result)


def test_huge_numeric_version_components_hold_for_human() -> None:
    deps = _load_dependencies()
    cfg = types.SimpleNamespace(
        dep_authors=("dependabot[bot]",),
        dep_land_policy="major_human",
        dep_human_paths_re="",
    )
    huge = "9" * 5000
    result = deps.classify_dependency_pr(
        {
            "author": {"login": "dependabot[bot]"},
            "title": "chore(deps): update pkg",
            "body": f"Bumps pkg from {huge}.0 to {huge}.1",
            "files": [],
        },
        cfg,
    )
    assert result.is_dep and result.bump == "unknown" and result.needs_human, result


def test_zero_padded_version_components_hold_for_human() -> None:
    deps = _load_dependencies()
    cfg = types.SimpleNamespace(
        dep_authors=("dependabot[bot]",),
        dep_land_policy="major_human",
        dep_human_paths_re="",
    )
    result = deps.classify_dependency_pr(
        {
            "author": {"login": "dependabot[bot]"},
            "title": "Bump pkg from 3.2.01 to 3.2.02",
            "body": "",
            "files": [],
        },
        cfg,
    )
    assert result.is_dep and result.bump == "unknown" and result.needs_human, result


def test_same_version_dependency_update_holds_for_human() -> None:
    deps = _load_dependencies()
    cfg = types.SimpleNamespace(
        dep_authors=("dependabot[bot]",),
        dep_land_policy="major_human",
        dep_human_paths_re="",
    )
    result = deps.classify_dependency_pr(
        {
            "author": {"login": "dependabot[bot]"},
            "title": "Bump library from 1.2.3 to 1.2.3",
            "body": "",
            "files": [],
        },
        cfg,
    )
    assert result.is_dep and result.bump == "unknown" and result.needs_human, result


def test_unfixable_gate_and_metadata_detection() -> None:
    deps = _load_dependencies()
    dep_major = deps.DepInfo(is_dep=True, bump="major", needs_human=True, human_reason="major bump", packages=(("redis", "6.4.0", "8.1.0"),))
    not_dep = deps.DepInfo(is_dep=False)

    # linked_issue with no closingIssuesReferences cannot be fixed by a credential-less fixer.
    reason_dep = deps.unfixable_gate_reason(
        ["linked_issue: no 'Fixes #N' / 'Closes #N' / 'Refs #N' link in the body"],
        {"number": 1529, "closingIssuesReferences": []},
        dep_major,
    )
    assert reason_dep and "linked_issue" in reason_dep and "pr-gates.toml" in reason_dep, reason_dep

    reason_human = deps.unfixable_gate_reason(
        ["linked_issue: body must reference an issue other than PR #42"],
        {"number": 42, "closingIssuesReferences": []},
        not_dep,
    )
    assert reason_human and "linked_issue" in reason_human, reason_human

    # If GitHub already has a separate linked issue, a fixer CAN add Refs #<N> to new-pr-body.md.
    fixable_issue = deps.unfixable_gate_reason(
        ["linked_issue: no 'Fixes #N' / 'Closes #N' / 'Refs #N' link in the body"],
        {"number": 42, "closingIssuesReferences": [{"number": 100}]},
        not_dep,
    )
    assert fixable_issue == "", fixable_issue

    # A body-only Refs link is also usable after a fixer removes a self-reference.
    fixable_body_ref = deps.unfixable_gate_reason(
        ["linked_issue: body must reference an issue other than PR #42"],
        {"number": 42, "body": "Refs #42 and Refs #100", "closingIssuesReferences": []},
        not_dep,
    )
    assert fixable_body_ref == "", fixable_body_ref

    # Spec/docs gates remain fixable by a fixer.
    assert deps.unfixable_gate_reason(
        ["WARNING spec_or_fix_brief: feature PR needs a changed docs/specs/*.md file"],
        {"number": 42, "closingIssuesReferences": []},
        not_dep,
    ) == ""

    # Metadata-only verdict detection.
    verdict_meta = (
        "FAIL\nhead abc\nFindings:\n"
        "- P2 pr.md:98 - The PR body uses its own number instead of a separate linked issue - trigger - cmd\n"
        "- P2 PR body:10 - missing linked issue - trigger - cmd\n"
        "Follow-up: none\n"
    )
    assert deps.metadata_only_findings(verdict_meta) is True
    assert deps.metadata_only_findings([
        "- P2 pr.md:98 - missing linked issue",
        "- P1 gates:0 - linked_issue: no Fixes #N",
    ]) is True

    verdict_code = (
        "FAIL\nhead abc\nFindings:\n"
        "- P2 scripts/relay/requirements.txt:7 - missing hash pin - trigger - cmd\n"
        "- P2 pr.md:98 - missing linked issue - trigger - cmd\n"
    )
    assert deps.metadata_only_findings(verdict_code) is False
    assert deps.metadata_only_findings("FAIL\nhead abc\nFindings:\nnone\n") is False


def test_config_dependencies_section() -> None:
    cfg_mod = _load_config_module()
    c = cfg_mod.Cfg()
    c.load({}, env={}, near=ROOT, fallback=ROOT)
    assert "dependabot[bot]" in c.dep_authors and c.dep_land_policy == "major_human"

    c.load(
        {
            "dependencies": {
                "authors": ["app/dependabot", "renovate[bot]"],
                "land_policy": "always_human",
                "human_paths_regex": r"\.github/workflows/",
            }
        },
        env={},
        near=ROOT,
        fallback=ROOT,
    )
    assert c.dep_authors == ("app/dependabot", "renovate[bot]")
    assert c.dep_land_policy == "always_human"
    assert c.dep_human_paths_re == r"\.github/workflows/"

    for bad in (
        {"dependencies": {"land_policy": "bogus"}},
        {"dependencies": {"human_paths_regex": "["}},
    ):
        failed = False
        try:
            c.load(bad, env={}, near=ROOT, fallback=ROOT)
        except SystemExit:
            failed = True
        assert failed, f"expected SystemExit for {bad}"


def _run_engine_scenarios(engine: str) -> None:
    tmp = pathlib.Path(tempfile.mkdtemp(prefix=f"dep-chain-{engine}--"))
    try:
        pc = _load_pr_chain(tmp)
        fixture_config.start_at_pr_steps()
        pc.OUR_AUTHORS = {"owner", "app/dependabot", "dependabot[bot]"}
        pc.CFG.dep_authors = ("dependabot[bot]", "app/dependabot", "renovate[bot]")
        pc.CFG.dep_land_policy = "major_human"
        pc.CFG.dep_human_paths_re = r"(\.github/workflows/|Cargo\.(?:toml|lock)$)"
        pc.chain_label = lambda pr, want: None
        pc.ledger = lambda **kw: None
        pc.log = lambda msg: None
        pc.claim = lambda pr: True
        pc.release = lambda pr: None
        pc.fetch = lambda i: "m"
        pc.fold = lambda pr, i: i["headRefOid"]
        pc.ci_pending = lambda pr, head: False
        pc.wait_ci = lambda pr, head, minutes=45: "GREEN"
        pc.review_thread_gate = lambda *a, **k: {"state": "clear"}
        pc.land = lambda pr, head, reviewer, approve_only=False: "MERGED"
        pc.file_followups = lambda pr, vp: None
        pc.main_only_move = lambda old, new: True
        pc.STOPFILE.unlink(missing_ok=True)

        args = types.SimpleNamespace(
            max_rounds=4, max_audits=2, vision_ok=False, no_gate=False, no_post=True, no_human=False,
            land=True, max_ui=3, review_model="rev", gate_model="gate", ui_model="ui", fix_model="fix",
        )

        # 1. Minor/patch dependency PR auto-lands cleanly without human gate.
        pr_num = 101
        shutil.rmtree(pc.WORK / "prs" / str(pr_num), ignore_errors=True)
        info_patch = {
            "number": pr_num, "state": "OPEN", "isCrossRepository": False, "isDraft": False,
            "author": {"login": "app/dependabot"}, "headRefName": "dependabot/pip/aiohttp-3.14.5",
            "headRefOid": "a" * 40, "baseRefName": "main", "labels": [{"name": "dependencies"}],
            "title": "chore(deps): bump aiohttp from 3.14.4 to 3.14.5",
            "body": "Bumps aiohttp from 3.14.4 to 3.14.5.",
            "closingIssuesReferences": [],
            "files": [{"path": "scripts/relay/requirements.txt"}],
        }
        pc.pr_info = lambda pr: info_patch
        pc.branch_head = lambda i: i["headRefOid"]
        pc.ci_red = lambda pr, head: []
        pc.gate_findings = lambda pr: []
        v_pass = tmp / "v_pass.md"
        v_pass.write_text("PASS\nhead " + "a" * 40 + "\nReason: lock installs cleanly.\n")
        pc.review = lambda pr, rnd, kind, model, post, old=None, extra="", **kw: ("PASS", v_pass, "a" * 40)
        dep_gate_calls = []
        pc.dependency_human_gate = lambda pr, head, dep, review_vp, a: (
            dep_gate_calls.append((pr, dep.bump)), pc.die(pr, "AWAIT-HUMAN", "dep gate")
        )[1]
        got = pc.run_chain(pr_num, args)
        assert got == "MERGED", (engine, "patch dep should auto-land", got)
        assert not dep_gate_calls, (engine, dep_gate_calls)

        # 2. Major dependency PR (redis 6.4.0 -> 8.1.0) parks at AWAIT-HUMAN via dependency_human_gate.
        pr_num = 102
        shutil.rmtree(pc.WORK / "prs" / str(pr_num), ignore_errors=True)
        info_major = {
            **info_patch,
            "number": pr_num,
            "headRefName": "dependabot/pip/scripts/relay/redis-8.1.0",
            "headRefOid": "b" * 40,
            "title": "chore(deps): bump redis from 6.4.0 to 8.1.0 in /scripts/relay",
            "body": "Bumps [redis](https://github.com/redis/redis-py) from 6.4.0 to 8.1.0.",
        }
        pc.pr_info = lambda pr: info_major
        v_major = tmp / "v_major.md"
        v_major.write_text(
            "PASS\nhead " + "b" * 40 + "\nAccepts: relay tests pass with redis 8.1.0\n"
            "Reason: major bump checked; no breaking API calls in scripts/relay.\n"
        )
        pc.review = lambda pr, rnd, kind, model, post, old=None, extra="", **kw: ("PASS", v_major, "b" * 40)
        dep_gate_calls.clear()
        got = pc.run_chain(pr_num, args)
        assert got == "AWAIT-HUMAN", (engine, "major dep should park AWAIT-HUMAN", got)
        assert dep_gate_calls == [(pr_num, "major")], (engine, dep_gate_calls)

        # 3. A major dependency PR that changes a UI path still posts its breaking-change summary.
        pr_num = 106
        shutil.rmtree(pc.WORK / "prs" / str(pr_num), ignore_errors=True)
        info_combined = {
            **info_major,
            "number": pr_num,
            "files": [
                {"path": "scripts/relay/requirements.txt"},
                {"path": "chain/board/prs.html"},
            ],
        }
        pc.pr_info = lambda pr: info_combined
        pc.ui_review = lambda pr, rnd, head, a: ("PASS", v_major, "b" * 40)
        screenshot_gate_calls = []
        pc.human_gate = lambda pr, head, ui_vp, a: (
            screenshot_gate_calls.append(pr), "SCREENSHOT-GATE"
        )[1]
        dep_gate_calls.clear()
        got = pc.run_chain(pr_num, args)
        assert got == "AWAIT-HUMAN", (engine, "combined dependency/UI PR should use dependency gate", got)
        assert dep_gate_calls == [(pr_num, "major")], (engine, dep_gate_calls)
        assert not screenshot_gate_calls, screenshot_gate_calls

        # 4. Unfixable linked_issue from gate_findings stops immediately at NEEDS-PERSON with 0 fixer calls.
        pr_num = 103
        shutil.rmtree(pc.WORK / "prs" / str(pr_num), ignore_errors=True)
        info_103 = {**info_major, "number": pr_num}
        pc.pr_info = lambda pr: info_103
        pc.gate_findings = lambda pr: ["linked_issue: no 'Fixes #N' / 'Closes #N' / 'Refs #N' link in the body"]
        fix_calls = []
        pc.fix = lambda *a, **kw: (fix_calls.append(a), (None, "fixer said BLOCKED"))[1]
        got = pc.run_chain(pr_num, args)
        assert got == "NEEDS-PERSON", (engine, "unfixable linked_issue gate must NEEDS-PERSON", got)
        assert not fix_calls, (engine, "fixer must never run for unfixable linked_issue", fix_calls)

        # 5. Unfixable linked_issue from ci_red (dod/ready-for-review only) stops immediately at NEEDS-PERSON.
        pr_num = 104
        shutil.rmtree(pc.WORK / "prs" / str(pr_num), ignore_errors=True)
        info_104 = {**info_major, "number": pr_num}
        pc.pr_info = lambda pr: info_104
        pc.gate_findings = lambda pr: []
        pc.ci_red = lambda pr, head: [{"name": "dod/ready-for-review", "detailsUrl": "https://github.com/o/r/runs/99"}]
        pc.check_summary = lambda url: ["- linked_issue: no 'Fixes #N' / 'Closes #N' / 'Refs #N' link in the body"]
        fix_calls.clear()
        got = pc.run_chain(pr_num, args)
        assert got == "NEEDS-PERSON", (engine, "ci_red dod linked_issue must NEEDS-PERSON", got)
        assert not fix_calls, (engine, "fixer must never run for ci_red linked_issue", fix_calls)

        # 6. Metadata-only reviewer FAIL + fixer BLOCKED stops immediately at NEEDS-PERSON (no RESTING loop).
        pr_num = 105
        shutil.rmtree(pc.WORK / "prs" / str(pr_num), ignore_errors=True)
        info_105 = {**info_major, "number": pr_num, "author": {"login": "owner"}}
        pc.pr_info = lambda pr: info_105
        pc.ci_red = lambda pr, head: []
        pc.gate_findings = lambda pr: []
        v_meta = tmp / "v_meta.md"
        v_meta.write_text(
            "FAIL\nhead " + "b" * 40 + "\nFindings:\n"
            "- P2 pr.md:98 - PR body references its own number instead of a separate linked issue - trigger - cmd\n"
        )
        pc.review = lambda pr, rnd, kind, model, post, old=None, extra="", **kw: ("FAIL", v_meta, "b" * 40)
        pc.fix = lambda *a, **kw: (None, "fixer said BLOCKED No separate linked issue exists")
        got = pc.run_chain(pr_num, args)
        assert got == "NEEDS-PERSON", (engine, "metadata-only BLOCKED must NEEDS-PERSON", got)

        # 6. rest_check at REST_STOP with metadata-only history routes to NEEDS-PERSON (no redesign / STUCK).
        pr_num = 106
        pr_dir = pc.WORK / "prs" / str(pr_num)
        shutil.rmtree(pr_dir, ignore_errors=True)
        (pr_dir / "r1-review").mkdir(parents=True)
        (pr_dir / "r1-review" / "verdict.md").write_text(v_meta.read_text())
        pc.state_path(pr_num).write_text(json.dumps({
            "status": "RESTING", "head": "b" * 40, "reviewed_head": "b" * 40,
            "last_verdict": "FAIL", "rest_total": pc.REST_STOP, "redesigns": 0,
        }))
        redesign_called = []
        pc.fix = lambda *a, **kw: (redesign_called.append(kw.get("prompt")), (None, "fixer said BLOCKED"))[1]
        got = pc.run_chain(pr_num, args)
        assert got == "NEEDS-PERSON", (engine, "metadata-only rest_stop must NEEDS-PERSON", got)
        assert not redesign_called, (engine, "redesign must not run on metadata-only history", redesign_called)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_chain_dependency_and_metadata_flows_both_engines() -> None:
    _run_engine_scenarios("flow")


def test_dependency_human_gate_comment_and_state() -> None:
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="dep-hgate--"))
    try:
        pc = _load_pr_chain(tmp)
        deps = _load_dependencies()
        pc.DRY = False
        pc.chain_label = lambda pr, want: None
        pc.ledger = lambda **kw: None
        pc.log = lambda msg: None
        pc.release = lambda pr: None
        pc.gh_json = lambda *a, **k: {"labels": []}
        posted_comments = []

        def fake_sh(*cmd, **kw):
            if cmd[:3] == ("gh", "label", "list"):
                return types.SimpleNamespace(returncode=0, stdout=pc.HUMAN_LABEL + "\n", stderr="")
            if cmd[:3] == ("gh", "pr", "comment"):
                body = cmd[cmd.index("--body") + 1]
                posted_comments.append(body)
                return types.SimpleNamespace(returncode=0, stdout="https://github.com/o/r/pull/1529#issuecomment-777\n", stderr="")
            if cmd[:2] == ("gh", "api") and "issues/comments/777" in cmd[2]:
                return types.SimpleNamespace(returncode=0, stdout="2026-12-02T17:00:00Z\n", stderr="")
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")

        pc.sh = fake_sh
        vp = tmp / "verdict.md"
        vp.write_text("PASS\nhead " + "c" * 40 + "\nAccepts: redis 8.1.0 hash lock ok\nReason: no breaking API usage found.\n")
        dep = deps.DepInfo(
            is_dep=True, bump="major", needs_human=True,
            human_reason="major version bump (redis 6.4.0 -> 8.1.0)",
            packages=(("redis", "6.4.0", "8.1.0"),),
        )
        res = pc.dependency_human_gate(1529, "c" * 40, dep, vp, types.SimpleNamespace())
        assert res == "AWAIT-HUMAN", res
        st = json.loads(pc.state_path(1529).read_text())
        assert st["status"] == "AWAIT-HUMAN"
        assert st["gate_kind"] == "dependency"
        assert st["gate_head"] == "c" * 40
        assert st["gate_comment"] == 777
        assert st["dep_bump"] == "major"
        assert len(posted_comments) == 1
        assert "kind=dependency" in posted_comments[0]
        assert "redis" in posted_comments[0] and "6.4.0" in posted_comments[0] and "8.1.0" in posted_comments[0]
        assert pc.HUMAN_LABEL in posted_comments[0]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_dependency_human_gate_takes_priority_over_ui_screenshots() -> None:
    chain_dir = str(ROOT / "chain")
    if chain_dir not in sys.path:
        sys.path.insert(0, chain_dir)
    import chain_steps

    calls = []
    pc = types.SimpleNamespace(
        set_state=lambda *a, **k: None,
        human_gate=lambda *a: calls.append("screenshots"),
        dependency_human_gate=lambda *a: calls.append("dependency summary"),
    )
    ctx = types.SimpleNamespace(
        pc=pc,
        a=types.SimpleNamespace(vision_ok=False, no_human=False, land=True),
        pr=7,
        head="abc",
        ui=True,
        dep=types.SimpleNamespace(needs_human=True),
        ui_vp="screens",
        summary_vp="audit",
        vp=None,
        approved=None,
    )

    assert chain_steps.mark_ready(ctx, {}) == "human_gate"
    chain_steps.human_gate(ctx, {})
    assert calls == ["dependency summary"]


def test_board_dependency_approval_and_detail() -> None:
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="dep-board--"))
    try:
        bd = _load_board(tmp)
        h1, h2 = "d" * 40, "e" * 40
        pr_doc = {
            "number": 1529, "title": "chore(deps): bump redis from 6.4.0 to 8.1.0 in /scripts/relay",
            "url": "https://github.com/o/r/pull/1529", "author": {"login": "app/dependabot"},
            "headRefName": "dependabot/pip/scripts/relay/redis-8.1.0", "headRefOid": h1,
            "baseRefName": "main", "isDraft": False, "state": "OPEN", "mergeable": "MERGEABLE",
            "mergeStateStatus": "CLEAN", "reviewDecision": "", "labels": [{"name": "dependencies"}],
            "mergedAt": None, "closedAt": None, "createdAt": "2026-12-01T10:00:00Z",
            "updatedAt": "2026-12-02T10:00:00Z", "additions": 4, "deletions": 4, "changedFiles": 2,
            "statusCheckRollup": [], "body": "Bumps redis from 6.4.0 to 8.1.0.",
            "comments": [], "reviews": [], "files": [{"path": "scripts/relay/requirements.in", "additions": 1, "deletions": 1}],
            "commits": [], "closingIssuesReferences": [],
        }
        writes = []
        bd.gh_json = lambda key, ttl, args, fresh=False: (bd.gh_cache.__setitem__(key, (time.time(), pr_doc if key.startswith("pr:") else [])), pr_doc if key.startswith("pr:") else [])[1]
        bd.gh_fetch = lambda key, args: dict(pr_doc)
        bd.gh_write = lambda args: writes.append(args)
        st_path = bd.WORK / "prs/1529/STATE.json"
        st_path.parent.mkdir(parents=True, exist_ok=True)
        st_path.write_text(json.dumps({
            "status": "AWAIT-HUMAN", "head": h1, "gate_head": h1,
            "gate_kind": "dependency", "gate_comment": 777,
            "dep_bump": "major", "dep_reason": "major version bump (redis 6.4.0 -> 8.1.0)",
        }))
        (bd.WORK / "ledger.jsonl").write_text("")

        det = bd.pr_detail(1529)
        assert not bd.table["busy"], "board test must not spawn background rate fetch thread"
        assert det["dep"]["is_dep"] is True and det["dep"]["bump"] == "major" and det["dep"]["needs_human"] is True, det.get("dep")

        # Approve succeeds without PNG screenshots for gate_kind=dependency.
        code, payload = bd.approve(1529, {"head": h1}, None, "127.0.0.1")
        assert code == 200 and "approved" in payload.get("saved", ""), (code, payload)
        assert writes == [["pr", "edit", "1529", "--add-label", bd.CONF.human_label]], writes

        # Moved head is still refused.
        pr_doc["headRefOid"] = h2
        code2, payload2 = bd.approve(1529, {"head": h1}, None, "127.0.0.1")
        assert code2 == 409 and h2[:8] in payload2.get("error", ""), (code2, payload2)

        # prs.html handles dependency human gate and skips false missing-issue warning.
        html = bd.PRS_PAGE.read_text()
        assert "gate_kind" in html and "Approve Update" in html
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_oversized_linked_issue_references_fail_closed() -> None:
    oversized_reference = "Refs #" + "9" * 5000
    dod = _load_pr_gates_dod()
    report = dod.evaluate(
        dod.DodConfig(enabled=True, checks=["linked_issue"]),
        dod.PRData(
            title="fix: handle linked issue",
            body=oversized_reference,
            commits=(),
            changed_files=(),
            unresolved_threads=0,
            review_comment_bodies=(),
            default_branch="main",
            default_branch_head="",
            merge_base_sha="",
            commits_behind_base=0,
            pull_number=1,
            pull_author_login="human",
        ),
    )
    assert report.failed_names() == ["linked_issue"], report.failed
    assert "no 'Fixes #N'" in report.detail_for("linked_issue"), report.failed


def test_collect_pr_data_does_not_fetch_oversized_linked_issue() -> None:
    dod = _load_pr_gates_dod()
    original_gh = dod._gh
    original_paginate = dod._gh_paginate

    class PaginationReached(Exception):
        pass

    def fake_gh(*args: str):
        assert args == ("api", "repos/example/repo/pulls/1"), args
        return {"title": "fix: parse issue links", "body": "Refs #" + "9" * 5000}

    def stop_at_pagination(endpoint: str):
        raise PaginationReached(endpoint)

    reached_pagination = False
    dod._gh = fake_gh
    dod._gh_paginate = stop_at_pagination
    try:
        try:
            dod.collect_pr_data("example/repo", 1, need_spec_or_fix_brief=True)
        except PaginationReached:
            reached_pagination = True
    finally:
        dod._gh = original_gh
        dod._gh_paginate = original_paginate
    assert reached_pagination, "collection should ignore oversized issue links before pagination"


def test_dependency_gate_treats_oversized_link_as_missing() -> None:
    deps = _load_dependencies()
    reason = deps.unfixable_gate_reason(
        ["linked_issue: no 'Fixes #N' / 'Closes #N' / 'Refs #N' link in the body"],
        {"number": 1, "body": "Refs #" + "9" * 5000, "closingIssuesReferences": []},
        deps.DepInfo(is_dep=False),
    )
    assert reason and "no separate linked issue exists" in reason, reason


def test_starter_pack_dod_bot_exemption_and_self_ref() -> None:
    dod = _load_pr_gates_dod()

    def make_pr(**overrides):
        base = {
            "title": "chore(deps): bump redis from 6.4.0 to 8.1.0",
            "body": "Bumps redis from 6.4.0 to 8.1.0.",
            "commits": (),
            "changed_files": ("scripts/relay/requirements.txt",),
            "unresolved_threads": 0,
            "review_comment_bodies": (),
            "default_branch": "main",
            "default_branch_head": "a" * 40,
            "merge_base_sha": "a" * 40,
            "commits_behind_base": 0,
            "pull_author_login": "dependabot[bot]",
            "head_sha": "b" * 40,
            "pull_number": 1529,
        }
        base.update(overrides)
        return dod.PRData(**base)

    # Default config is fail-closed: dependabot[bot] still fails linked_issue unless configured.
    default_cfg = dod.DodConfig(enabled=True, checks=["linked_issue"])
    rep_default = dod.evaluate(default_cfg, make_pr())
    assert rep_default.failed_names() == ["linked_issue"], rep_default.failed

    # Self-referencing Refs #<pr> is rejected for non-exempt authors.
    rep_self = dod.evaluate(default_cfg, make_pr(pull_author_login="maarco", body="Refs #1529"))
    assert rep_self.failed_names() == ["linked_issue"]
    assert "1529" in rep_self.detail_for("linked_issue"), rep_self.failed

    rep_self_with_other = dod.evaluate(
        default_cfg, make_pr(pull_author_login="maarco", body="Refs #1529 and Fixes #400")
    )
    assert rep_self_with_other.failed_names() == ["linked_issue"]

    # A separate linked issue passes.
    rep_ok = dod.evaluate(default_cfg, make_pr(pull_author_login="maarco", body="Fixes #400"))
    assert not rep_ok.failed, rep_ok.failed

    # Configured linked_issue_exempt_authors exempts dependabot[bot] AND app/dependabot (normalized).
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="dod-cfg--"))
    try:
        cfg_file = tmp / "pr-gates.toml"
        cfg_file.write_text(
            '[pr_gates.dod]\n'
            'enabled = true\n'
            'checks = ["linked_issue"]\n'
            'linked_issue_exempt_authors = ["app/dependabot", "renovate[bot]"]\n'
            'linked_issue_exempt_batch_authors = ["kollaborai"]\n'
        )
        cfg = dod.load_config(cfg_file)
        assert dod.evaluate(cfg, make_pr(pull_author_login="dependabot[bot]")).failed == []
        assert dod.evaluate(cfg, make_pr(pull_author_login="app/dependabot")).failed == []
        assert dod.evaluate(cfg, make_pr(pull_author_login="Renovate[bot]")).failed == []
        exempt_self_ref = dod.evaluate(
            cfg, make_pr(pull_author_login="dependabot[bot]", body="Refs #1529 and Fixes #400")
        )
        assert exempt_self_ref.failed_names() == ["linked_issue"], exempt_self_ref.failed
        # Non-exempt human author still fails without an issue.
        assert dod.evaluate(cfg, make_pr(pull_author_login="maarco")).failed_names() == ["linked_issue"]

        # Non-fork merge-flow batch PR from configured batch author passes when landing dep-only PRs.
        batch_body = 'Lands 1 approved PRs.\n\n<!-- merge-flow {"base": "aaa", "heads": {"1529": "bbb"}} -->\n'
        batch_pr = make_pr(
            pull_author_login="kollaborai",
            body=batch_body,
            head_ref="merge-flow/batch-20261202",
            is_cross_repository=False,
        )
        assert dod.evaluate(cfg, batch_pr).failed == []
        # Fork PR or non-merge-flow branch from kollaborai is NOT exempted.
        assert dod.evaluate(cfg, make_pr(
            pull_author_login="kollaborai", body=batch_body, head_ref="merge-flow/batch-1", is_cross_repository=True
        )).failed_names() == ["linked_issue"]
        assert dod.evaluate(cfg, make_pr(
            pull_author_login="kollaborai", body="normal PR", head_ref="fix/something", is_cross_repository=False
        )).failed_names() == ["linked_issue"]

        # Duplicate normalized authors fail load_config.
        bad_cfg = tmp / "bad.toml"
        bad_cfg.write_text(
            '[pr_gates.dod]\n'
            'enabled = true\n'
            'linked_issue_exempt_authors = ["app/dependabot", "dependabot[bot]"]\n'
        )
        raised = False
        try:
            dod.load_config(bad_cfg)
        except dod.ConfigError:
            raised = True
        assert raised, "expected ConfigError on duplicate normalized exempt authors"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_dependency_classifier_ignores_quoted_release_notes() -> None:
    deps = _load_dependencies()
    cfg = types.SimpleNamespace(
        dep_authors=("dependabot[bot]",),
        dep_land_policy="major_human",
        dep_human_paths_re="",
    )
    result = deps.classify_dependency_pr(
        {
            "author": {"login": "dependabot[bot]"},
            "title": "Bump redis from 8.2.0 to 8.2.1",
            "body": (
                "<details><summary>Release notes</summary>\n\n"
                "Updates rojopolis/spellcheck-github-actions from 0.68.0 to 1.0.0.\n"
                "</details>\n\nBumps redis from 8.2.0 to 8.2.1."
            ),
            "files": [],
        },
        cfg,
    )
    assert result.bump == "patch" and not result.needs_human, result
    assert result.packages == (("redis", "8.2.0", "8.2.1"),), result.packages


def test_dependency_classifier_reads_group_table_after_body_cut() -> None:
    deps = _load_dependencies()
    cfg = types.SimpleNamespace(
        dep_authors=("dependabot[bot]",),
        dep_land_policy="major_human",
        dep_human_paths_re="",
    )
    names = tuple(f"package-{index}" for index in range(1, 10))

    def group_body(last_version: str) -> str:
        rows = ["| Package | From | To |", "| --- | --- | --- |"]
        rows.extend(
            f"| `{name}` | `1.0.0` | `{last_version if index == 9 else '1.0.1'}` |"
            for index, name in enumerate(names, 1)
        )
        rows.extend(
            f"Updates `{name}` from 1.0.0 to 1.0.1."
            for name in names[:7]
        )
        return "\n".join(rows)

    info = {
        "author": {"login": "dependabot[bot]"},
        "title": "chore(deps): update group with 9 updates",
        "body": group_body("1.0.1"),
        "files": [],
    }
    result = deps.classify_dependency_pr(info, cfg)
    assert result.bump == "patch" and not result.needs_human, result
    assert tuple(package for package, _, _ in result.packages) == names, result.packages

    info["body"] = group_body("2.0.0")
    major = deps.classify_dependency_pr(info, cfg)
    assert major.bump == "major" and major.needs_human, major
    assert ("package-9", "1.0.0", "2.0.0") in major.packages, major.packages


def test_dependency_classifier_ignores_nested_and_unclosed_details() -> None:
    deps = _load_dependencies()
    cfg = types.SimpleNamespace(
        dep_authors=("dependabot[bot]",),
        dep_land_policy="major_human",
        dep_human_paths_re="",
    )
    result = deps.classify_dependency_pr(
        {
            "author": {"login": "dependabot[bot]"},
            "title": "chore(deps): update libraries",
            "body": (
                "Updates aiohttp from 3.14.4 to 3.14.5.\n"
                "<details><summary>Quoted notes</summary>\n"
                "Updates redis from 6.0.0 to 8.0.0.\n"
                "<details>Updates fastapi from 1.0.0 to 3.0.0.</details>\n"
                "</details>\n"
                "Updates requests from 2.0.0 to 2.0.1.\n"
                "<details>\nUpdates hidden from 1.0.0 to 9.0.0."
            ),
            "files": [],
        },
        cfg,
    )
    assert result.bump == "patch" and not result.needs_human, result
    assert result.packages == (
        ("aiohttp", "3.14.4", "3.14.5"),
        ("requests", "2.0.0", "2.0.1"),
    ), result.packages


def test_dependency_classifier_ignores_details_tags_in_html_comments() -> None:
    deps = _load_dependencies()
    cfg = types.SimpleNamespace(
        dep_authors=("dependabot[bot]",),
        dep_land_policy="major_human",
        dep_human_paths_re="",
    )
    result = deps.classify_dependency_pr(
        {
            "author": {"login": "dependabot[bot]"},
            "title": "Bump redis from 8.2.0 to 8.2.1",
            "body": (
                "<!-- example: <details> -->\n"
                "Updates openssl from 3.0.0 to 5.0.0."
            ),
            "files": [],
        },
        cfg,
    )
    assert result.bump == "major" and result.needs_human, result
    assert result.packages == (
        ("redis", "8.2.0", "8.2.1"),
        ("openssl", "3.0.0", "5.0.0"),
    ), result.packages


def test_dependency_classifier_ignores_details_tags_in_fenced_code() -> None:
    deps = _load_dependencies()
    cfg = types.SimpleNamespace(
        dep_authors=("dependabot[bot]",),
        dep_land_policy="major_human",
        dep_human_paths_re="",
    )
    for fence in ("```", "~~~~"):
        result = deps.classify_dependency_pr(
            {
                "author": {"login": "dependabot[bot]"},
                "title": "chore(deps): update libraries",
                "body": (
                    "Updates aiohttp from 3.14.4 to 3.14.5.\n\n"
                    f"Example markup:\n{fence}html\n<details>\n{fence}\n\n"
                    "Updates redis from 6.0.0 to 8.0.0."
                ),
                "files": [],
            },
            cfg,
        )
        assert result.bump == "major" and result.needs_human, result
        assert result.packages == (
            ("aiohttp", "3.14.4", "3.14.5"),
            ("redis", "6.0.0", "8.0.0"),
        ), result.packages


def test_dependency_classifier_holds_when_declared_package_count_is_short() -> None:
    deps = _load_dependencies()
    cfg = types.SimpleNamespace(
        dep_authors=("dependabot[bot]",),
        dep_land_policy="major_human",
        dep_human_paths_re="",
    )
    updates = "\n".join(
        f"Updates package-{index} from 1.0.0 to 1.0.1."
        for index in range(1, 8)
    )
    cases = (
        ("chore(deps): update group with 9 updates", updates),
        ("chore(deps): update group", f"Group with 9 updates\n{updates}"),
    )
    for title, body in cases:
        result = deps.classify_dependency_pr(
            {
                "author": {"login": "dependabot[bot]"},
                "title": title,
                "body": body,
                "files": [],
            },
            cfg,
        )
        assert result.bump == "unknown" and result.needs_human, result


def test_dependency_classifier_ignores_details_tags_in_inline_code() -> None:
    deps = _load_dependencies()
    cfg = types.SimpleNamespace(
        dep_authors=("dependabot[bot]",),
        dep_land_policy="major_human",
        dep_human_paths_re="",
    )
    result = deps.classify_dependency_pr(
        {
            "author": {"login": "dependabot[bot]"},
            "title": "Bump redis from 8.2.0 to 8.2.1",
            "body": (
                "<details><summary>Notes</summary>\n"
                "Use `</details>` literally.\n"
                "Updates spellcheck from 0.68.0 to 1.0.0.\n"
                "</details>"
            ),
            "files": [],
        },
        cfg,
    )
    assert result.bump == "patch" and not result.needs_human, result
    assert result.packages == (("redis", "8.2.0", "8.2.1"),), result.packages


def test_dependency_classifier_ignores_escaped_inline_code_delimiters() -> None:
    deps = _load_dependencies()
    cfg = types.SimpleNamespace(
        dep_authors=("dependabot[bot]",),
        dep_land_policy="major_human",
        dep_human_paths_re="",
    )
    result = deps.classify_dependency_pr(
        {
            "author": {"login": "dependabot[bot]"},
            "title": "Bump redis from 8.2.0 to 8.2.1",
            "body": (
                "<details>\nLiteral \\` marker\n</details>\n"
                "Updates `openssl` from 3.0.0 to 5.0.0."
            ),
            "files": [],
        },
        cfg,
    )
    assert result.bump == "major" and result.needs_human, result
    assert result.packages == (
        ("redis", "8.2.0", "8.2.1"),
        ("openssl", "3.0.0", "5.0.0"),
    ), result.packages


def test_dependency_classifier_ignores_inline_code_dependency_examples() -> None:
    deps = _load_dependencies()
    cfg = types.SimpleNamespace(
        dep_authors=("dependabot[bot]",),
        dep_land_policy="major_human",
        dep_human_paths_re="",
    )
    result = deps.classify_dependency_pr(
        {
            "author": {"login": "dependabot[bot]"},
            "title": "Bump redis from 8.2.0 to 8.2.1",
            "body": "Example: `Updates spellcheck from 0.68.0 to 1.0.0`.",
            "files": [],
        },
        cfg,
    )
    assert result.bump == "patch" and not result.needs_human, result
    assert result.packages == (("redis", "8.2.0", "8.2.1"),), result.packages


def test_dependency_classifier_does_not_count_duplicate_package_rows_twice() -> None:
    deps = _load_dependencies()
    cfg = types.SimpleNamespace(
        dep_authors=("dependabot[bot]",),
        dep_land_policy="major_human",
        dep_human_paths_re="",
    )
    result = deps.classify_dependency_pr(
        {
            "author": {"login": "dependabot[bot]"},
            "title": "chore(deps): group update",
            "body": (
                "Group with 2 updates\n\n"
                "| Package | From | To |\n"
                "| --- | --- | --- |\n"
                "| foo | v1.0.0 | v1.1.0 |\n\n"
                "Updates foo from 1.0 to 1.1."
            ),
            "files": [],
        },
        cfg,
    )
    assert result.bump == "unknown" and result.needs_human, result


def test_dependency_classifier_ignores_multiline_inline_code_table() -> None:
    deps = _load_dependencies()
    cfg = types.SimpleNamespace(
        dep_authors=("dependabot[bot]",),
        dep_land_policy="major_human",
        dep_human_paths_re="",
    )
    result = deps.classify_dependency_pr(
        {
            "author": {"login": "dependabot[bot]"},
            "title": "Bump redis from 8.2.0 to 8.2.1",
            "body": (
                "Example format:\n`\n"
                "| Package | From | To |\n"
                "| --- | --- | --- |\n"
                "| example | 1.0.0 | 9.0.0 |\n`"
            ),
            "files": [],
        },
        cfg,
    )
    assert result.bump == "patch" and not result.needs_human, result
    assert result.packages == (("redis", "8.2.0", "8.2.1"),), result.packages


def test_dependency_classifier_ignores_indented_code_details() -> None:
    deps = _load_dependencies()
    cfg = types.SimpleNamespace(
        dep_authors=("dependabot[bot]",),
        dep_land_policy="major_human",
        dep_human_paths_re="",
    )
    result = deps.classify_dependency_pr(
        {
            "author": {"login": "dependabot[bot]"},
            "title": "chore(deps): update libraries",
            "body": (
                "Updates aiohttp from 3.14.4 to 3.14.5.\n\n"
                "    <details>\n"
                "    literal code example\n\n"
                "Updates redis from 6.0.0 to 8.0.0."
            ),
            "files": [],
        },
        cfg,
    )
    assert result.bump == "major" and result.needs_human, result
    assert ("redis", "6.0.0", "8.0.0") in result.packages, result.packages


def test_dependency_classifier_returns_for_max_length_unmatched_backticks() -> None:
    deps = _load_dependencies()
    body = "".join("`" * width + "x" for width in range(1, 301))
    body += "x" * (65536 - len(body))
    assert len(body) == 65536
    cfg = types.SimpleNamespace(
        dep_authors=("dependabot[bot]",),
        dep_land_policy="major_human",
        dep_human_paths_re="",
    )
    info = {
        "author": {"login": "dependabot[bot]"},
        "title": "Bump redis from 8.2.0 to 8.2.1",
        "body": body,
        "files": [],
    }
    worker = multiprocessing.get_context("fork").Process(
        target=deps.classify_dependency_pr, args=(info, cfg)
    )
    worker.start()
    worker.join(2.0)
    finished = not worker.is_alive()
    if not finished:
        worker.terminate()
        worker.join()
    assert finished, "classifier did not return within 2 seconds for 65,536 unmatched backticks"


def _dependency_classifier_bump_worker(deps, info, cfg, output) -> None:
    output.put(deps.classify_dependency_pr(info, cfg).bump)


def test_dependency_classifier_returns_for_max_body_with_many_inline_spans() -> None:
    deps = _load_dependencies()
    update = "Updates p from 1.0.0 to 2.0.0. "
    body = "`x` " * 8000 + update * 1000
    body += "x" * (65536 - len(body))
    assert len(body) == 65536
    cfg = types.SimpleNamespace(
        dep_authors=("dependabot[bot]",),
        dep_land_policy="major_human",
        dep_human_paths_re="",
    )
    info = {
        "author": {"login": "dependabot[bot]"},
        "title": "chore(deps): updates",
        "body": body,
        "files": [],
    }
    context = multiprocessing.get_context("fork")
    output = context.Queue()
    worker = context.Process(
        target=_dependency_classifier_bump_worker,
        args=(deps, info, cfg, output),
    )
    worker.start()
    worker.join(2.0)
    finished = not worker.is_alive()
    if not finished:
        worker.terminate()
        worker.join()
    assert finished, "classifier did not return within 2 seconds for 65,536 spans and updates"
    assert output.get(timeout=0.2) == "major"


def test_dependency_classifier_reads_updates_in_nested_list_text() -> None:
    deps = _load_dependencies()
    cfg = types.SimpleNamespace(
        dep_authors=("dependabot[bot]",),
        dep_land_policy="major_human",
        dep_human_paths_re="",
    )
    bodies = (
        "  - Group details\n    Updates openssl from 3.0.0 to 5.0.0.",
        "  - Group details\n    - Nested group\n      Updates openssl from 3.0.0 to 5.0.0.",
    )
    for body in bodies:
        result = deps.classify_dependency_pr(
            {
                "author": {"login": "dependabot[bot]"},
                "title": "Bump redis from 8.2.0 to 8.2.1",
                "body": body,
                "files": [],
            },
            cfg,
        )
        assert result.bump == "major" and result.needs_human, result
        assert ("openssl", "3.0.0", "5.0.0") in result.packages, result.packages


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok   " + name)
