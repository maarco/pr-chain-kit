"""Blank UI review screenshots must not produce a pass or reach the human gate."""

import fixture_config  # noqa: I001

import importlib.machinery
import importlib.util
import os
import struct
import sys
import tempfile
import types
import zlib
from pathlib import Path


def solid_png(color=(255, 255, 255)):
    width, height = 8, 4
    raw = b"".join(b"\0" + bytes(color) * width for _ in range(height))

    def chunk(kind, data):
        crc = zlib.crc32(kind + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", crc)

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def transparent_white_png():
    pixels = bytes(value for alpha in (251, 252, 253, 254, 255) for value in (255, 255, 255, alpha))

    def chunk(kind, data):
        crc = zlib.crc32(kind + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", crc)

    header = struct.pack(">IIBBBBB", 5, 1, 8, 6, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(b"\0" + pixels)) + chunk(b"IEND", b""))


def malformed_png_with_idat_before_ihdr():
    pixels = bytes((255, 0, 0, 0, 255, 0, 0, 0, 255, 255, 255, 0, 255, 0, 255))

    def chunk(kind, data):
        crc = zlib.crc32(kind + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", crc)

    header = struct.pack(">IIBBBBB", 5, 1, 8, 2, 0, 0, 0)
    image_data = zlib.compress(b"\0" + pixels)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IDAT", image_data)
            + chunk(b"IHDR", header) + chunk(b"IEND", b""))


def malformed_png_with_bad_idat_crc():
    pixels = bytes((255, 0, 0, 0, 255, 0, 0, 0, 255, 255, 255, 0, 255, 0, 255))

    def chunk(kind, data, corrupt_crc=False):
        crc = zlib.crc32(kind + data) & 0xFFFFFFFF
        if corrupt_crc:
            crc ^= 1
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", crc)

    header = struct.pack(">IIBBBBB", 5, 1, 8, 2, 0, 0, 0)
    image_data = zlib.compress(b"\0" + pixels)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", image_data, corrupt_crc=True) + chunk(b"IEND", b""))


def png_with_invalid_filter_after_five_colors():
    pixels = bytes((255, 0, 0, 0, 255, 0, 0, 0, 255, 255, 255, 0, 0, 0, 0))

    def chunk(kind, data):
        crc = zlib.crc32(kind + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", crc)

    header = struct.pack(">IIBBBBB", 5, 2, 8, 2, 0, 0, 0)
    image_data = zlib.compress(b"\0" + pixels + b"\x05" + pixels)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", image_data) + chunk(b"IEND", b""))


def load_chain(tmp_path):
    os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
    os.environ["KIT_WORK"] = str(tmp_path / "work")
    os.environ["PR_CHAIN_WT_ROOT"] = str(tmp_path / "wt")
    source = Path(__file__).resolve().parents[2] / "bin" / "pr-chain"
    name = f"issue395_{tmp_path.name}"
    loader = importlib.machinery.SourceFileLoader(name, str(source))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    sys.modules[name] = module
    loader.exec_module(module)
    return module


def test_blank_review_screenshot_is_retried_once_then_returns_no_verdict():
    with tempfile.TemporaryDirectory() as directory:
        _test_blank_review_screenshot_is_retried_once_then_returns_no_verdict(Path(directory))


def _test_blank_review_screenshot_is_retried_once_then_returns_no_verdict(tmp_path):
    chain = load_chain(tmp_path)
    calls = []
    chain.DRY = False
    chain.UI_STACK = Path("stack-script")
    chain.pr_info = lambda _pr: {
        "title": "UI change", "body": "", "author": {"login": "owner"},
        "files": [{"path": "web/App.tsx"}], "closingIssuesReferences": [],
    }
    chain.fetch = lambda _info: "main"
    chain.make_wt = lambda path, _head: Path(path).mkdir(parents=True, exist_ok=True)
    chain.drop_wt = lambda _path: None
    chain.read_only_worktree_changed = lambda *_args: False
    chain.term_shots = lambda *_args: "none"
    chain.render = lambda *_args, **_kwargs: "brief"
    chain.pr_body_guidance = lambda *_args: ""
    chain.ui_focus = lambda *_args: "focus"
    chain.sh = lambda *_args, **_kwargs: types.SimpleNamespace(
        returncode=0, stdout="http://127.0.0.1:1\n", stderr=""
    )
    chain.ledger = lambda **_kwargs: None
    chain.log = lambda _message: None
    chain.write_readonly_proof = lambda *_args: None

    def run_agent(_role, _model, _brief, _cwd, outdir, _pr):
        calls.append(outdir)
        shots = Path(outdir) / "shots"
        shots.mkdir(exist_ok=True)
        (shots / "relay-v1-phone-desktop-dark.png").write_bytes(solid_png())
        (Path(outdir) / "ui-verdict.md").write_text("PASS\nhead h\nSummary: rendered")
        return {}

    chain.run_agent = run_agent
    verdict, _path, _head = chain.ui_review(
        7, 1, "h" * 40, types.SimpleNamespace(ui_model="vision", no_post=True)
    )

    assert verdict == "NO-VERDICT", f"blank screenshot was accepted as {verdict}"
    assert len(calls) == 2, f"expected one screenshot retry, got {len(calls)} runs"


def test_shooter_retry_record_stops_ui_review_after_persistent_blank():
    with tempfile.TemporaryDirectory() as directory:
        tmp_path = Path(directory)
        chain = load_chain(tmp_path)
        calls = []
        chain.DRY = False
        chain.UI_STACK = Path("stack-script")
        chain.pr_info = lambda _pr: {
            "title": "UI change", "body": "", "author": {"login": "owner"},
            "files": [{"path": "web/App.tsx"}], "closingIssuesReferences": [],
        }
        chain.fetch = lambda _info: "main"
        chain.make_wt = lambda path, _head: Path(path).mkdir(parents=True, exist_ok=True)
        chain.drop_wt = lambda _path: None
        chain.read_only_worktree_changed = lambda *_args: False
        chain.term_shots = lambda *_args: "none"
        chain.render = lambda *_args, **_kwargs: "brief"
        chain.pr_body_guidance = lambda *_args: ""
        chain.ui_focus = lambda *_args: "focus"
        chain.sh = lambda *_args, **_kwargs: types.SimpleNamespace(
            returncode=0, stdout="http://127.0.0.1:1\n", stderr=""
        )
        chain.ledger = lambda **_kwargs: None
        chain.log = lambda _message: None
        chain.write_readonly_proof = lambda *_args: None

        def run_agent(_role, _model, _brief, _cwd, outdir, _pr):
            calls.append(outdir)
            shots = Path(outdir) / "shots"
            shots.mkdir(exist_ok=True)
            image = shots / "relay-v1-phone-desktop-dark.png"
            if len(calls) == 1:
                image.write_bytes(solid_png())
                (shots / "screenshot-retries.json").write_text(
                    '{"retried": ["relay-v1-phone-desktop-dark"], '
                    '"blank": ["relay-v1-phone-desktop-dark"]}'
                )
            else:
                image.write_bytes((Path(__file__).resolve().parents[2] / "docs/images/issue-73-spend-budget.png").read_bytes())
            (Path(outdir) / "ui-verdict.md").write_text("PASS\nhead h\nSummary: rendered")
            return {}

        chain.run_agent = run_agent
        verdict, _path, _head = chain.ui_review(
            7, 1, "h" * 40, types.SimpleNamespace(ui_model="vision", no_post=True)
        )

        assert verdict == "NO-VERDICT", f"persistent blank screenshot reached status {verdict}"
        assert len(calls) == 1, f"shooter retry should end review, got {len(calls)} runs"


def test_unretried_blank_screenshot_still_gets_one_retry():
    with tempfile.TemporaryDirectory() as directory:
        tmp_path = Path(directory)
        chain = load_chain(tmp_path)
        calls = []
        chain.DRY = False
        chain.UI_STACK = Path("stack-script")
        chain.pr_info = lambda _pr: {
            "title": "UI change", "body": "", "author": {"login": "owner"},
            "files": [{"path": "web/App.tsx"}], "closingIssuesReferences": [],
        }
        chain.fetch = lambda _info: "main"
        chain.make_wt = lambda path, _head: Path(path).mkdir(parents=True, exist_ok=True)
        chain.drop_wt = lambda _path: None
        chain.read_only_worktree_changed = lambda *_args: False
        chain.term_shots = lambda *_args: "none"
        chain.render = lambda *_args, **_kwargs: "brief"
        chain.pr_body_guidance = lambda *_args: ""
        chain.ui_focus = lambda *_args: "focus"
        chain.sh = lambda *_args, **_kwargs: types.SimpleNamespace(
            returncode=0, stdout="http://127.0.0.1:1\n", stderr=""
        )
        chain.ledger = lambda **_kwargs: None
        chain.log = lambda _message: None
        chain.write_readonly_proof = lambda *_args: None
        visible = (Path(__file__).resolve().parents[2] / "docs/images/issue-73-spend-budget.png").read_bytes()

        def run_agent(_role, _model, _brief, _cwd, outdir, _pr):
            calls.append(outdir)
            shots = Path(outdir) / "shots"
            shots.mkdir(exist_ok=True)
            (shots / "retried-desktop-dark.png").write_bytes(solid_png())
            if len(calls) == 1:
                (shots / "unretried-phone-dark.png").write_bytes(solid_png())
                (shots / "screenshot-retries.json").write_text(
                    '{"retried": ["retried-desktop-dark"]}'
                )
            else:
                (shots / "unretried-phone-dark.png").write_bytes(visible)
            (Path(outdir) / "ui-verdict.md").write_text("PASS\nhead h\nSummary: rendered")
            return {}

        chain.run_agent = run_agent
        verdict, _path, _head = chain.ui_review(
            7, 1, "h" * 40, types.SimpleNamespace(ui_model="vision", no_post=True)
        )

        assert len(calls) == 2, f"unretried blank screenshot did not get a retry; got {len(calls)} runs"
        assert verdict == "NO-VERDICT", f"persistent blank screenshot reached status {verdict}"


def test_human_gate_does_not_publish_blank_screenshots():
    with tempfile.TemporaryDirectory() as directory:
        _test_human_gate_does_not_publish_blank_screenshots(Path(directory), solid_png())


def test_human_gate_does_not_publish_alpha_varied_blank_screenshots():
    with tempfile.TemporaryDirectory() as directory:
        _test_human_gate_does_not_publish_blank_screenshots(Path(directory), transparent_white_png())


def test_cached_pass_with_blank_screenshot_is_left_alone_under_dry_run():
    with tempfile.TemporaryDirectory() as directory:
        tmp_path = Path(directory)
        chain = load_chain(tmp_path)
        chain.WORK = tmp_path / "work"
        chain.DRY = True
        head = "h" * 40
        review = chain.WORK / "prs" / "7" / "r1-ui"
        shots = review / "shots"
        shots.mkdir(parents=True)
        verdict_path = review / "ui-verdict.md"
        verdict_path.write_text(f"PASS\nhead {head}\nSummary: rendered")
        (shots / "screen.png").write_bytes(solid_png())
        chain.pr_info = lambda _pr: {
            "title": "UI change", "body": "", "files": [], "closingIssuesReferences": [],
        }
        chain.fetch = lambda _info: "main"
        chain.has_readonly_proof = lambda *_args: True
        result = chain.ui_review(
            7, 1, head, types.SimpleNamespace(ui_model="vision", no_post=True)
        )

        assert result[0] == "DRY", f"dry run on a cached blank PASS returned {result[0]}"
        assert verdict_path.read_text() == f"PASS\nhead {head}\nSummary: rendered", "dry run rewrote the cached verdict"


def test_cached_pass_with_blank_screenshot_is_rejected_when_no_retry_is_left():
    with tempfile.TemporaryDirectory() as directory:
        tmp_path = Path(directory)
        chain = load_chain(tmp_path)
        chain.WORK = tmp_path / "work"
        chain.DRY = False
        head = "h" * 40
        review = chain.WORK / "prs" / "7" / "r1-ui"
        shots = review / "shots"
        shots.mkdir(parents=True)
        verdict_path = review / "ui-verdict.md"
        verdict_path.write_text(f"PASS\nhead {head}\nSummary: rendered")
        (shots / "screen.png").write_bytes(solid_png())
        (shots / "screenshot-retries.json").write_text('{"retried": ["screen"]}')
        chain.pr_info = lambda _pr: {
            "title": "UI change", "body": "", "files": [], "closingIssuesReferences": [],
        }
        chain.fetch = lambda _info: "main"
        chain.has_readonly_proof = lambda *_args: True
        result = chain.ui_review(
            7, 1, head, types.SimpleNamespace(ui_model="vision", no_post=True)
        )

        assert result[0] == "NO-VERDICT", f"cached blank screenshot returned {result[0]}"
        assert verdict_path.read_text().startswith("NO-VERDICT\n"), "cached PASS was left reusable"


def test_cached_blank_pass_is_reshot_when_retry_is_unused():
    with tempfile.TemporaryDirectory() as directory:
        tmp_path = Path(directory)
        chain = load_chain(tmp_path)
        chain.WORK = tmp_path / "work"
        chain.DRY = False
        chain.UI_STACK = Path("stack-script")
        head = "h" * 40
        review = chain.WORK / "prs" / "7" / "r1-ui"
        shots = review / "shots"
        shots.mkdir(parents=True)
        (review / "ui-verdict.md").write_text(f"PASS\nhead {head}\nSummary: rendered")
        (shots / "screen.png").write_bytes(solid_png())
        visible = (Path(__file__).resolve().parents[2] / "docs/images/issue-73-spend-budget.png").read_bytes()
        calls = []
        chain.pr_info = lambda _pr: {
            "title": "UI change", "body": "", "author": {"login": "owner"},
            "files": [{"path": "web/App.tsx"}], "closingIssuesReferences": [],
        }
        chain.fetch = lambda _info: "main"
        chain.has_readonly_proof = lambda *_args: True
        chain.retire_wt = lambda *_args: None
        chain.make_wt = lambda path, _head: Path(path).mkdir(parents=True, exist_ok=True)
        chain.drop_wt = lambda _path: None
        chain.clean_stack = lambda *_args: None
        chain.read_only_worktree_changed = lambda *_args: False
        chain.term_shots = lambda *_args: "none"
        chain.render = lambda *_args, **_kwargs: "brief"
        chain.pr_body_guidance = lambda *_args: ""
        chain.ui_focus = lambda *_args: "focus"
        chain.sh = lambda *_args, **_kwargs: types.SimpleNamespace(
            returncode=0, stdout="http://127.0.0.1:1\n", stderr=""
        )
        chain.ledger = lambda **_kwargs: None
        chain.log = lambda _message: None
        chain.write_readonly_proof = lambda *_args: None

        def run_agent(_role, _model, _brief, _cwd, outdir, _pr):
            calls.append(outdir)
            out = Path(outdir) / "shots"
            out.mkdir(exist_ok=True)
            (out / "screen.png").write_bytes(visible)
            (Path(outdir) / "ui-verdict.md").write_text(f"PASS\nhead {head}\nSummary: rendered")
            return {}

        chain.run_agent = run_agent
        verdict, _path, _head = chain.ui_review(
            7, 1, head, types.SimpleNamespace(ui_model="vision", no_post=True)
        )

        assert verdict == "PASS", f"cached blank screenshot was not re-shot; got {verdict}"
        assert len(calls) == 1, f"expected one re-shoot, got {len(calls)} agent runs"


def _test_human_gate_does_not_publish_blank_screenshots(tmp_path, screenshot):
    chain = load_chain(tmp_path)
    chain.DRY = False
    ui_vp = tmp_path / "r1-ui" / "ui-verdict.md"
    shots = ui_vp.parent / "shots"
    shots.mkdir(parents=True)
    ui_vp.write_text("PASS\nSummary: rendered")
    (shots / "relay-v1-phone-desktop-dark.png").write_bytes(screenshot)
    events = []
    chain.die = lambda _pr, status, _why: events.append(("die", status)) or status
    chain.gh_json = lambda *_args, **_kwargs: {"labels": []}
    chain.state_path = lambda _pr: tmp_path / "missing-state.json"
    chain.push_shots = lambda *_args: events.append(("push",)) or ("commit", "shots/7")
    chain.sh = lambda *args, **_kwargs: (events.append(args), types.SimpleNamespace(
        returncode=0, stdout="https://github.com/o/r/pull/7#issuecomment-1", stderr=""
    ))[1]
    chain.set_state = lambda *_args, **_kwargs: None
    chain.ledger = lambda **_kwargs: None

    result = chain.human_gate(7, "h" * 40, ui_vp, None)

    assert result == "NO-VERDICT", f"screenshot reached status {result}"
    assert not any(event[0] in {"push", "gh"} for event in events), events


def test_human_gate_does_not_publish_malformed_screenshots():
    with tempfile.TemporaryDirectory() as directory:
        tmp_path = Path(directory)
        chain = load_chain(tmp_path)
        chain.DRY = False
        ui_vp = tmp_path / "r1-ui" / "ui-verdict.md"
        shots = ui_vp.parent / "shots"
        shots.mkdir(parents=True)
        ui_vp.write_text("PASS\nSummary: rendered")
        (shots / "bad-order.png").write_bytes(malformed_png_with_idat_before_ihdr())
        events = []
        chain.die = lambda _pr, status, _why: events.append(("die", status)) or status
        chain.gh_json = lambda *_args, **_kwargs: {"labels": []}
        chain.state_path = lambda _pr: tmp_path / "missing-state.json"
        chain.push_shots = lambda *_args: events.append(("push",)) or ("commit", "shots/7")
        chain.sh = lambda *args, **_kwargs: (events.append(args), types.SimpleNamespace(
            returncode=0, stdout="https://github.com/o/r/pull/7#issuecomment-1", stderr=""
        ))[1]
        chain.set_state = lambda *_args, **_kwargs: None
        chain.ledger = lambda **_kwargs: None

        result = chain.human_gate(7, "h" * 40, ui_vp, None)

        assert result == "NO-VERDICT", f"malformed screenshot reached status {result}"
        assert not any(event[0] in {"push", "gh"} for event in events), events


def test_human_gate_does_not_publish_bad_crc_screenshots():
    with tempfile.TemporaryDirectory() as directory:
        tmp_path = Path(directory)
        chain = load_chain(tmp_path)
        chain.DRY = False
        ui_vp = tmp_path / "r1-ui" / "ui-verdict.md"
        shots = ui_vp.parent / "shots"
        shots.mkdir(parents=True)
        ui_vp.write_text("PASS\nSummary: rendered")
        (shots / "bad-crc.png").write_bytes(malformed_png_with_bad_idat_crc())
        events = []
        chain.die = lambda _pr, status, _why: events.append(("die", status)) or status
        chain.gh_json = lambda *_args, **_kwargs: {"labels": []}
        chain.state_path = lambda _pr: tmp_path / "missing-state.json"
        chain.push_shots = lambda *_args: events.append(("push",)) or ("commit", "shots/7")
        chain.sh = lambda *args, **_kwargs: (events.append(args), types.SimpleNamespace(
            returncode=0, stdout="https://github.com/o/r/pull/7#issuecomment-1", stderr=""
        ))[1]
        chain.set_state = lambda *_args, **_kwargs: None
        chain.ledger = lambda **_kwargs: None

        result = chain.human_gate(7, "h" * 40, ui_vp, None)

        assert result == "NO-VERDICT", f"bad-CRC screenshot reached status {result}"
        assert not any(event[0] in {"push", "gh"} for event in events), events


def test_human_gate_does_not_publish_invalid_filter_screenshots():
    with tempfile.TemporaryDirectory() as directory:
        _test_human_gate_does_not_publish_blank_screenshots(
            Path(directory), png_with_invalid_filter_after_five_colors()
        )


def test_cached_pass_retries_untried_blank_when_another_blank_was_retried():
    with tempfile.TemporaryDirectory() as directory:
        tmp_path = Path(directory)
        chain = load_chain(tmp_path)
        chain.WORK = tmp_path / "work"
        chain.DRY = False
        chain.UI_STACK = Path("stack-script")
        head = "h" * 40
        review = chain.WORK / "prs" / "7" / "r1-ui"
        shots = review / "shots"
        shots.mkdir(parents=True)
        (review / "ui-verdict.md").write_text(f"PASS\nhead {head}\nSummary: rendered")
        (shots / "already-retried.png").write_bytes(solid_png())
        (shots / "still-untried.png").write_bytes(solid_png())
        (shots / "screenshot-retries.json").write_text(
            '{"retried": ["already-retried"], "blank": ["already-retried"]}'
        )
        visible = (Path(__file__).resolve().parents[2] / "docs/images/issue-73-spend-budget.png").read_bytes()
        calls = []
        chain.pr_info = lambda _pr: {
            "title": "UI change", "body": "", "author": {"login": "owner"},
            "files": [{"path": "web/App.tsx"}], "closingIssuesReferences": [],
        }
        chain.fetch = lambda _info: "main"
        chain.has_readonly_proof = lambda *_args: True
        chain.retire_wt = lambda *_args: None
        chain.make_wt = lambda path, _head: Path(path).mkdir(parents=True, exist_ok=True)
        chain.drop_wt = lambda _path: None
        chain.clean_stack = lambda *_args: None
        chain.read_only_worktree_changed = lambda *_args: False
        chain.term_shots = lambda *_args: "none"
        chain.render = lambda *_args, **_kwargs: "brief"
        chain.pr_body_guidance = lambda *_args: ""
        chain.ui_focus = lambda *_args: "focus"
        chain.sh = lambda *_args, **_kwargs: types.SimpleNamespace(
            returncode=0, stdout="http://127.0.0.1:1\n", stderr=""
        )
        chain.ledger = lambda **_kwargs: None
        chain.log = lambda _message: None
        chain.write_readonly_proof = lambda *_args: None

        def run_agent(_role, _model, _brief, _cwd, outdir, _pr):
            calls.append(outdir)
            out = Path(outdir) / "shots"
            out.mkdir(parents=True, exist_ok=True)
            (out / "already-retried.png").write_bytes(solid_png())
            (out / "still-untried.png").write_bytes(visible)
            (out / "screenshot-retries.json").write_text('{"retried": ["already-retried"]}')
            (Path(outdir) / "ui-verdict.md").write_text(f"PASS\nhead {head}\nSummary: rendered")
            return {}

        chain.run_agent = run_agent
        verdict, _path, _head = chain.ui_review(
            7, 1, head, types.SimpleNamespace(ui_model="vision", no_post=True)
        )

        assert len(calls) == 1, f"untried blank screenshot skipped its retry; got {len(calls)} runs"
        assert (shots / "still-untried.png").read_bytes() == visible, "the untried screenshot was not replaced"
        assert verdict == "NO-VERDICT", f"previously retried blank screenshot was accepted as {verdict}"


def _ui_review_with_retry_record(tmp_path, record, cached):
    chain = load_chain(tmp_path)
    chain.WORK = tmp_path / "work"
    chain.DRY = False
    chain.UI_STACK = Path("stack-script")
    head = "h" * 40
    review = chain.WORK / "prs" / "7" / "r1-ui"
    visible = (Path(__file__).resolve().parents[2] / "docs/images/issue-73-spend-budget.png").read_bytes()
    calls = []
    if cached:
        shots = review / "shots"
        shots.mkdir(parents=True)
        (review / "ui-verdict.md").write_text(f"PASS\nhead {head}\nSummary: rendered")
        (shots / "screen.png").write_bytes(solid_png())
        (shots / "screenshot-retries.json").write_bytes(record)
    chain.pr_info = lambda _pr: {
        "title": "UI change", "body": "", "author": {"login": "owner"},
        "files": [{"path": "web/App.tsx"}], "closingIssuesReferences": [],
    }
    chain.fetch = lambda _info: "main"
    chain.has_readonly_proof = lambda *_args: True
    chain.retire_wt = lambda *_args: None
    chain.make_wt = lambda path, _head: Path(path).mkdir(parents=True, exist_ok=True)
    chain.drop_wt = lambda _path: None
    chain.clean_stack = lambda *_args: None
    chain.read_only_worktree_changed = lambda *_args: False
    chain.term_shots = lambda *_args: "none"
    chain.render = lambda *_args, **_kwargs: "brief"
    chain.pr_body_guidance = lambda *_args: ""
    chain.ui_focus = lambda *_args: "focus"
    chain.sh = lambda *_args, **_kwargs: types.SimpleNamespace(
        returncode=0, stdout="http://127.0.0.1:1\n", stderr=""
    )
    chain.ledger = lambda **_kwargs: None
    chain.log = lambda _message: None
    chain.write_readonly_proof = lambda *_args: None

    def run_agent(_role, _model, _brief, _cwd, outdir, _pr):
        calls.append(outdir)
        out = Path(outdir) / "shots"
        out.mkdir(parents=True, exist_ok=True)
        if cached or len(calls) > 1:
            (out / "screen.png").write_bytes(visible)
        else:
            (out / "screen.png").write_bytes(solid_png())
            (out / "screenshot-retries.json").write_bytes(record)
        (Path(outdir) / "ui-verdict.md").write_text(f"PASS\nhead {head}\nSummary: rendered")
        return {}

    chain.run_agent = run_agent
    verdict, _path, _head = chain.ui_review(
        7, 1, head, types.SimpleNamespace(ui_model="vision", no_post=True)
    )
    return chain, verdict, calls


def test_malformed_shooter_retry_record_does_not_crash_ui_review():
    bad_records = (b'{"retried": null}', b'{"retried": [["a"]]}', b'{"retried": ["\xff"]}')
    for record in bad_records:
        for cached in (True, False):
            with tempfile.TemporaryDirectory() as directory:
                _chain, verdict, calls = _ui_review_with_retry_record(Path(directory), record, cached)
            expected_runs = 1 if cached else 2
            assert verdict == "PASS" and len(calls) == expected_runs, (
                f"{record!r} cached={cached}: verdict {verdict}, {len(calls)} runs"
            )


def test_shooter_retry_record_keeps_only_string_names():
    with tempfile.TemporaryDirectory() as directory:
        tmp_path = Path(directory)
        chain = load_chain(tmp_path)
        shots = tmp_path / "shots"
        shots.mkdir()
        (shots / "screenshot-retries.json").write_bytes(b'{"retried": ["a", 3, null, ["b"]]}')
        assert chain.retried_shots(shots) == {"a"}, chain.retried_shots(shots)


def load_quality():
    spec = importlib.util.spec_from_file_location(
        "screenshot_quality_395", Path(__file__).resolve().parents[1] / "screenshot_quality.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def png_file(header, raw):
    def chunk(kind, data):
        crc = zlib.crc32(kind + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", crc)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def png_16_bit_rgb():
    colors = ((0x1234, 0x5678, 0x9ABC), (0xFFFF, 0, 0), (0, 0xFFFF, 0), (0, 0, 0xFFFF), (0x8000, 0x8000, 0x8000))
    row = b"".join(struct.pack(">HHH", *color) for color in colors)
    return png_file(struct.pack(">IIBBBBB", 5, 2, 16, 2, 0, 0, 0), b"\0" + row + b"\0" + row)


def png_adam7_1x1():
    return png_file(struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 1), b"\0\xff\0\0")


def png_rgb_with_bit_depth_1():
    return png_file(struct.pack(">IIBBBBB", 5, 1, 1, 2, 0, 0, 0), b"\0" + bytes(3))


def test_valid_png_this_reader_cannot_decode_is_unknown_not_blank():
    quality = load_quality()
    with tempfile.TemporaryDirectory() as directory:
        shots = Path(directory)
        (shots / "deep-color.png").write_bytes(png_16_bit_rgb())
        (shots / "adam7.png").write_bytes(png_adam7_1x1())
        assert quality.screenshot_color_count(shots / "deep-color.png") is None, "valid 16-bit PNG must be unknown"
        assert quality.screenshot_color_count(shots / "adam7.png") is None, "valid Adam7 PNG must be unknown"
        assert quality.blank_screenshots(shots) == [], "unknown PNGs were reported as blank"
        (shots / "bad-depth.png").write_bytes(png_rgb_with_bit_depth_1())
        assert quality.blank_screenshots(shots) == ["bad-depth.png"], "a bit depth invalid for the color type must stay blank"


def test_human_gate_publishes_valid_16_bit_screenshot():
    with tempfile.TemporaryDirectory() as directory:
        tmp_path = Path(directory)
        chain = load_chain(tmp_path)
        chain.DRY = False
        ui_vp = tmp_path / "r1-ui" / "ui-verdict.md"
        shots = ui_vp.parent / "shots"
        shots.mkdir(parents=True)
        ui_vp.write_text("PASS\nSummary: rendered")
        (shots / "deep-color.png").write_bytes(png_16_bit_rgb())
        events = []
        chain.die = lambda _pr, status, _why: events.append(("die", status)) or status
        chain.gh_json = lambda *_args, **_kwargs: {"labels": []}
        chain.state_path = lambda _pr: tmp_path / "missing-state.json"
        chain.push_shots = lambda *_args: events.append(("push",)) or ("commit", "shots/7")
        chain.sh = lambda *args, **_kwargs: (events.append(args), types.SimpleNamespace(
            returncode=0, stdout="https://github.com/o/r/pull/7#issuecomment-1", stderr=""
        ))[1]
        chain.set_state = lambda *_args, **_kwargs: None
        chain.ledger = lambda **_kwargs: None

        result = chain.human_gate(7, "h" * 40, ui_vp, None)

        assert ("push",) in events, f"valid 16-bit screenshot was held back with status {result}"
        assert result == "AWAIT-HUMAN", f"valid 16-bit screenshot returned {result}"


if __name__ == "__main__":
    test_blank_review_screenshot_is_retried_once_then_returns_no_verdict()
    test_shooter_retry_record_stops_ui_review_after_persistent_blank()
    test_unretried_blank_screenshot_still_gets_one_retry()
    test_human_gate_does_not_publish_blank_screenshots()
    test_human_gate_does_not_publish_alpha_varied_blank_screenshots()
    test_cached_pass_with_blank_screenshot_is_left_alone_under_dry_run()
    test_cached_pass_with_blank_screenshot_is_rejected_when_no_retry_is_left()
    test_cached_blank_pass_is_reshot_when_retry_is_unused()
    test_cached_pass_retries_untried_blank_when_another_blank_was_retried()
    test_human_gate_does_not_publish_malformed_screenshots()
    test_human_gate_does_not_publish_bad_crc_screenshots()
    test_human_gate_does_not_publish_invalid_filter_screenshots()
    test_malformed_shooter_retry_record_does_not_crash_ui_review()
    test_shooter_retry_record_keeps_only_string_names()
    test_valid_png_this_reader_cannot_decode_is_unknown_not_blank()
    test_human_gate_publishes_valid_16_bit_screenshot()
    print("PASS issue #395 blank screenshot guards")
