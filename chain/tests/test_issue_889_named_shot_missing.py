"""A UI PASS cannot send a person screenshots it did not name and save."""

import fixture_config  # noqa: I001
import importlib.machinery
import importlib.util
import os
import struct
import sys
import tempfile
import types
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
from shared_approval import seal_evidence  # noqa: E402


def png_with_width(width):
    colors = ((255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0), (0, 255, 255))
    raw = b"".join(b"\0" + b"".join(bytes(colors[index % len(colors)]) for index in range(width)) for _ in range(2))

    def chunk(kind, data):
        crc = zlib.crc32(kind + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", crc)

    header = struct.pack(">IIBBBBB", width, 2, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


class NamedShotGate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        work = Path(self.tmp.name)
        environment = patch.dict(os.environ, {
            "PR_CHAIN_CONFIG": fixture_config.path(),
            "KIT_WORK": str(work / "work"),
            "PR_CHAIN_WT_ROOT": str(work / "wt"),
        })
        environment.start()
        self.addCleanup(environment.stop)
        loader = importlib.machinery.SourceFileLoader("issue889_chain", str(ROOT / "bin/pr-chain"))
        self.chain = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        sys.modules[loader.name] = self.chain
        loader.exec_module(self.chain)
        __import__("gh_legacy").legacy(self.chain)

    def gate(self, listed, saved):
        ui_dir = Path(self.tmp.name) / "ui"
        shots = ui_dir / "shots"
        shots.mkdir(parents=True)
        for name in saved:
            (shots / name).write_bytes(png_with_width(5))
        ui_vp = ui_dir / "ui-verdict.md"
        ui_vp.write_text(f"PASS\nShots: {listed}\nSummary: the UI is ready\n")
        commands = []

        def shell(*args, **_kwargs):
            commands.append(args)
            output = "human-approved\n"
            if args[:3] == ("gh", "pr", "comment"):
                output = "https://example.invalid/pull/889#issuecomment-123"
            elif args[:2] == ("gh", "api"):
                output = "2026-12-29T00:00:00Z"
            return types.SimpleNamespace(returncode=0, stdout=output, stderr="")

        with patch.object(self.chain, "DRY", False), \
                patch.object(self.chain, "gh_json", return_value={"labels": []}), \
                patch.object(self.chain, "push_shots", return_value=("commit", "shots/889")) as push, \
                patch.object(self.chain, "set_state"), \
                patch.object(self.chain, "die", side_effect=lambda _pr, status, _why: status) as die, \
                patch.object(self.chain, "sh", side_effect=shell):
            seal_evidence(ui_vp, "h" * 40)
            result = self.chain.human_gate(889, "h" * 40, ui_vp, None)

        manifest = ui_dir / "screenshot-evidence.json"
        return result, manifest.exists(), push, die

    def test_missing_named_shot_blocks_the_gate_and_names_the_file(self):
        result, sealed, push, die = self.gate("proof-dialog.png, proof-mobile.png", ["proof-dialog.png"])

        self.assertEqual(result, "NO-VERDICT")
        self.assertFalse(sealed)
        self.assertIn("proof-mobile.png", die.call_args.args[2])
        push.assert_not_called()

    def test_all_named_shots_allow_the_gate(self):
        result, sealed, push, _die = self.gate("proof-dialog.png, proof-mobile.png", [
            "proof-dialog.png", "proof-mobile.png",
        ])

        self.assertEqual(result, "AWAIT-HUMAN")
        self.assertTrue(sealed)
        push.assert_called_once()

    def test_shots_none_keeps_the_existing_gate_behavior(self):
        result, sealed, push, _die = self.gate("none", ["proof-dialog.png"])

        self.assertEqual(result, "AWAIT-HUMAN")
        self.assertTrue(sealed)
        push.assert_called_once()


if __name__ == "__main__":
    raise SystemExit(unittest.main())
