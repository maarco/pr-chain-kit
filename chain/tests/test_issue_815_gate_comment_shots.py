"""The human UI gate describes the screenshots and review gaps it actually has."""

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


def png_with_width(width):
    colors = ((255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0), (0, 255, 255))
    raw = b"".join(b"\0" + b"".join(bytes(colors[index % len(colors)]) for index in range(width)) for _ in range(2))

    def chunk(kind, data):
        crc = zlib.crc32(kind + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", crc)

    header = struct.pack(">IIBBBBB", width, 2, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


class GateCommentScreenshots(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        work = Path(self.tmp.name)
        os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
        os.environ["KIT_WORK"] = str(work / "work")
        os.environ["PR_CHAIN_WT_ROOT"] = str(work / "wt")
        loader = importlib.machinery.SourceFileLoader("issue815_chain", str(ROOT / "bin/pr-chain"))
        self.chain = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        sys.modules[loader.name] = self.chain
        loader.exec_module(self.chain)
        __import__("gh_legacy").legacy(self.chain)

    def gate_comment(self, widths, verdict, remove_after_push=False, unreadable_after_push=False,
                     replacement_after_push=False):
        ui_dir = Path(self.tmp.name) / "ui"
        shots = ui_dir / "shots"
        shots.mkdir(parents=True)
        for index, width in enumerate(widths):
            (shots / f"shot-{index}.png").write_bytes(png_with_width(width))
        ui_vp = ui_dir / "ui-verdict.md"
        ui_vp.write_text(verdict)
        commands = []
        pushed = False
        original_open = Path.open

        def deny_unreadable_png_after_push(path, *args, **kwargs):
            if unreadable_after_push and pushed and path.suffix == ".png":
                raise PermissionError("simulated read denial after upload")
            return original_open(path, *args, **kwargs)

        def shell(*args, **_kwargs):
            commands.append(args)
            output = "human-approved\n"
            if args[:3] == ("gh", "pr", "comment"):
                output = "https://example.invalid/pull/815#issuecomment-123"
            elif args[:2] == ("gh", "api"):
                output = "2026-12-29T00:00:00Z"
            return types.SimpleNamespace(returncode=0, stdout=output, stderr="")

        def publish(*_args):
            nonlocal pushed
            if remove_after_push:
                next(shots.glob("*.png")).unlink()
            if replacement_after_push:
                next(shots.glob("*.png")).write_bytes(png_with_width(390))
            pushed = True
            return "commit", "shots/815"

        with patch.object(Path, "open", deny_unreadable_png_after_push), \
                patch.object(self.chain, "DRY", False), \
                patch.object(self.chain, "gh_json", return_value={"labels": []}), \
                patch.object(self.chain, "push_shots", side_effect=publish), \
                patch.object(self.chain, "set_state"), \
                patch.object(self.chain, "die", return_value="AWAIT-HUMAN"), \
                patch.object(self.chain, "sh", side_effect=shell):
            self.assertEqual(self.chain.human_gate(815, "h" * 40, ui_vp, None), "AWAIT-HUMAN")

        comment = next(args[args.index("--body") + 1] for args in commands if args[:3] == ("gh", "pr", "comment"))
        return comment

    def test_two_desktop_shots_name_their_width_and_unshot_states(self):
        comment = self.gate_comment(
            [1280, 1280],
            "PASS\nSummary: The settings screen looks good.\n"
            "Not shot: idle/empty voiceprint settings, completed recording, delete confirmation, error states, "
            "sibling settings panel, and 820/390 widths or light theme.\n",
        )
        lead = next(line for line in comment.splitlines() if line.startswith("The UI review passed"))
        self.assertIn("2 images", lead)
        self.assertIn("1280", lead)
        self.assertNotIn("820", lead)
        self.assertNotIn("390", lead)
        self.assertNotIn("dark", lead.lower())
        self.assertNotIn("light", lead.lower())
        self.assertIn(
            "Not shown: idle/empty voiceprint settings, completed recording, delete confirmation, error states, "
            "sibling settings panel, and 820/390 widths or light theme.",
            comment,
        )

    def test_three_widths_are_all_named(self):
        comment = self.gate_comment([1440, 820, 390], "PASS\nSummary: all good\n")
        lead = next(line for line in comment.splitlines() if line.startswith("The UI review passed"))
        for width in ("1440", "820", "390"):
            self.assertIn(width, lead)

    def test_not_shot_none_is_omitted(self):
        comment = self.gate_comment([1280], "PASS\nSummary: all good\nNot shot: none\n")
        self.assertNotIn("Not shown:", comment)

    def test_missing_not_shot_line_is_omitted(self):
        comment = self.gate_comment([1280], "PASS\nSummary: all good\n")
        self.assertNotIn("Not shown:", comment)

    def test_removed_after_upload_does_not_crash_comment_generation(self):
        comment = self.gate_comment([1280], "PASS\nSummary: all good\n", remove_after_push=True)
        lead = next(line for line in comment.splitlines() if line.startswith("The UI review passed"))
        self.assertIn("1 images", lead)
        self.assertIn("widths: 1280", lead)

    def test_permission_denied_after_upload_retains_uploaded_width(self):
        comment = self.gate_comment([1280], "PASS\nSummary: all good\n", unreadable_after_push=True)
        lead = next(line for line in comment.splitlines() if line.startswith("The UI review passed"))
        self.assertIn("1 images", lead)
        self.assertIn("widths: 1280", lead)

    def test_local_replacement_after_upload_does_not_change_reported_width(self):
        comment = self.gate_comment([1280], "PASS\nSummary: all good\n", replacement_after_push=True)
        lead = next(line for line in comment.splitlines() if line.startswith("The UI review passed"))
        self.assertIn("widths: 1280", lead)
        self.assertNotIn("390", lead)


if __name__ == "__main__":
    unittest.main()
