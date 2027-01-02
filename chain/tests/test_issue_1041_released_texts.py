"""#1041: a text of the agents that nobody edited follows the installed release; an edited one stays as it is."""
import fixture_config  # noqa: I001
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import shutil
import threading
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
loader = importlib.machinery.SourceFileLoader("issue1041_board", str(ROOT / "bin/pr-chain-board"))
board = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(board)
config, shared_config = board.config, board.config.shared_config

SETTINGS = json.loads(Path(fixture_config.__file__).with_name("test-settings.json").read_text())


class ReleasedTexts(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="pr-chain-1041-")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.manifest = shared_config.create_manifest(self.root / "config", ROOT, SETTINGS)
        self.copies = self.root / "config/prompts"
        # The next release: every text got a new line.
        self.kit = self.root / "next-release"
        shutil.copytree(ROOT / "chain/prompts", self.kit)
        for text in self.kit.glob("*.md"):
            text.write_text(text.read_text() + "A line of the next release.\n")
        change = patch.object(shared_config, "KIT_PROMPTS", self.kit, create=True)
        change.start()
        self.addCleanup(change.stop)

    def in_use(self, name):
        return shared_config.load_manifest(self.manifest)[2][name]

    def test_an_unedited_copy_follows_the_installed_release(self):
        for name in ("review.md", "build.md", "field-guide.md"):
            self.assertEqual(self.in_use(name), self.kit / name)
        self.assertNotIn("next release", (self.copies / "review.md").read_text(), "saved files are not rewritten")

    def test_an_edited_copy_wins(self):
        (self.copies / "review.md").write_text("My own review text.\n")
        self.assertEqual(self.in_use("review.md"), self.copies / "review.md")
        self.assertEqual(self.in_use("fix.md"), self.kit / "fix.md", "one edit does not hold back the other texts")

    def test_a_configuration_from_before_this_change_follows_too(self):
        """It has no record of what was copied: the list of texts that were released once decides."""
        listed = self.root / "config/prompts.json"
        data = json.loads(listed.read_text())
        data.pop("copied", None)
        listed.write_text(json.dumps(data))
        old = "The review text of an early release.\n"
        (self.copies / "review.md").write_text(old)
        self.assertEqual(self.in_use("review.md"), self.copies / "review.md", "an unknown text counts as edited")
        released = self.root / "released.json"
        released.write_text(json.dumps({"review.md": [hashlib.sha256(old.encode()).hexdigest()]}))
        with patch.object(shared_config, "RELEASED_PROMPTS", released, create=True):
            self.assertEqual(self.in_use("review.md"), self.kit / "review.md")

    def test_a_copy_identical_to_current_text_is_unedited_without_copy_metadata(self):
        listed = self.root / "config/prompts.json"
        data = json.loads(listed.read_text())
        data.pop("copied")
        listed.write_text(json.dumps(data))
        current = ROOT / "chain/prompts"

        with patch.object(shared_config, "KIT_PROMPTS", current):
            self.assertEqual(self.in_use("build.md"), current / "build.md")

    def test_a_text_that_the_release_no_longer_has_stays(self):
        (self.kit / "scout.md").unlink()
        self.assertEqual(self.in_use("scout.md"), self.copies / "scout.md")

    def test_a_saved_edit_goes_to_the_copy_and_is_used_from_then_on(self):
        kit_text = (self.kit / "fix.md").read_text()
        sections, _paths, prompts, _guide = shared_config.load_manifest(self.manifest)
        prompts["fix.md"] = self.kit / "fix.md"  # the board is editing the prompt selected for use
        with (patch.object(config, "SHARED_CONFIG", sections), patch.object(config, "SHARED_PROMPTS", prompts),
              patch.object(config, "CFG_PATH", self.manifest), patch.object(board, "PROMPT_DIR", self.copies)):
            ok, message = board.apply_config({"save_prompt": {"name": "fix.md", "text": kit_text + "My line.\n"}})
            self.assertTrue(ok, message)
            self.assertTrue(config.prompt_file("fix.md").read_text().endswith("My line.\n"), "the board shows the edit at once")
        self.assertEqual((self.kit / "fix.md").read_text(), kit_text, "the release's file is never written")
        self.assertEqual(self.in_use("fix.md"), self.copies / "fix.md")

    def test_an_old_text_saved_with_a_custom_copy_path_stays_selected(self):
        prompts_file = self.copies.parent / "prompts.json"
        data = json.loads(prompts_file.read_text())
        data["templates"]["review"] = "custom/review.md"
        prompts_file.write_text(json.dumps(data))
        custom = self.copies.parent / "custom/review.md"
        custom.parent.mkdir()
        old = (self.copies / "review.md").read_text()
        custom.write_text(old)
        sections, _paths, prompts, _guide = shared_config.load_manifest(self.manifest)
        prompts["review.md"] = self.kit / "review.md"
        with (patch.object(config, "SHARED_CONFIG", sections), patch.object(config, "SHARED_PROMPTS", prompts),
              patch.object(config, "CFG_PATH", self.manifest), patch.object(board, "PROMPT_DIR", self.copies)):
            ok, message = board.apply_config({"save_prompt": {"name": "review.md", "text": old}})
            self.assertTrue(ok, message)
        self.assertEqual(self.in_use("review.md"), custom)

    def test_a_legacy_history_marker_in_the_default_folder_keeps_a_custom_copy(self):
        prompts_file = self.copies.parent / "prompts.json"
        data = json.loads(prompts_file.read_text())
        data["templates"]["review"] = "custom/review.md"
        prompts_file.write_text(json.dumps(data))
        custom = self.copies.parent / "custom/review.md"
        custom.parent.mkdir()
        old = (self.copies / "review.md").read_text()
        custom.write_text(old)
        history = self.copies / ".history"
        history.mkdir()
        (history / "review.md.20260101-000000").write_text(old)
        self.assertEqual(self.in_use("review.md"), custom)

    def test_an_unreadable_history_folder_keeps_a_saved_old_prompt(self):
        history = self.copies / ".history"
        history.mkdir()
        (history / "review.md.saved").write_bytes((self.copies / "review.md").read_bytes())
        history.chmod(0)
        try:
            self.assertEqual(self.in_use("review.md"), self.copies / "review.md")
        finally:
            history.chmod(0o700)

    def test_a_failed_save_does_not_pin_an_unedited_copy(self):
        sections, _paths, prompts, _guide = shared_config.load_manifest(self.manifest)
        prompts["fix.md"] = self.kit / "fix.md"
        text = (self.kit / "fix.md").read_text() + "Saved line.\n"
        with (patch.object(config, "SHARED_CONFIG", sections), patch.object(config, "SHARED_PROMPTS", prompts),
              patch.object(config, "CFG_PATH", self.manifest), patch.object(board, "PROMPT_DIR", self.copies),
              patch.object(board, "write_atomic", side_effect=OSError("simulated full disk")),
              self.assertRaisesRegex(OSError, "full disk")):
            board.apply_config({"save_prompt": {"name": "fix.md", "text": text}})
        self.assertEqual(self.in_use("fix.md"), self.kit / "fix.md")

    def test_a_failed_concurrent_save_keeps_the_successful_marker(self):
        sections, _paths, prompts, _guide = shared_config.load_manifest(self.manifest)
        prompts["review.md"] = self.kit / "review.md"
        history = self.copies / ".history/review.md.20260101-000000"
        checks = threading.Barrier(2)
        second_replace, first_replace = threading.Event(), threading.Event()
        original_exists, original_replace = Path.exists, os.replace
        replace_count, lock = [0], threading.Lock()

        def exists(path):
            if path == history:
                checks.wait(timeout=5)
                return False
            return original_exists(path)

        def replace(src, dst):
            with lock:
                replace_count[0] += 1
                index = replace_count[0]
            if index == 1:
                self.assertTrue(second_replace.wait(5))
                result = original_replace(src, dst)
                first_replace.set()
                return result
            second_replace.set()
            self.assertTrue(first_replace.wait(5))
            return original_replace(src, dst)

        results = []

        def save():
            try:
                results.append(board.apply_config({"save_prompt": {
                    "name": "review.md", "text": (self.copies / "review.md").read_text()}}))
            except OSError as exc:
                results.append(exc)

        with (patch.object(shared_config, "KIT_PROMPTS", self.kit), patch.object(config, "CFG_PATH", self.manifest),
              patch.object(config, "SHARED_CONFIG", sections), patch.object(config, "SHARED_PROMPTS", prompts),
              patch.object(board.time, "strftime", return_value="20260101-000000"),
              patch.object(Path, "exists", exists), patch.object(board.os, "replace", replace)):
            threads = [threading.Thread(target=save) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(5)

        self.assertTrue(all(not thread.is_alive() for thread in threads))
        self.assertEqual(sum(isinstance(result, tuple) and result[0] for result in results), 1)
        self.assertEqual(sum(isinstance(result, OSError) for result in results), 1)
        self.assertEqual(self.in_use("review.md"), self.copies / "review.md",
                         "the failed request removed the successful save marker")
        self.assertEqual(len(list((self.copies / ".history").glob("review.md.*"))), 1)

    def test_an_old_text_that_a_person_put_back_on_the_board_stays(self):
        old = (self.copies / "fix.md").read_text()
        (self.copies / ".history").mkdir()
        (self.copies / ".history/fix.md.20260101-000000").write_text("what was there before\n")
        (self.copies / "fix.md").write_text(old)
        self.assertEqual(self.in_use("fix.md"), self.copies / "fix.md")

    def test_the_list_names_every_text_that_was_copied_so_far(self):
        released_path = ROOT / "chain/prompts-released.json"
        self.assertTrue(released_path.is_file(), "the closed list covers copies made before this change")
        released = json.loads(released_path.read_text())
        self.assertGreaterEqual(released.keys(), {"addendum.md", "build.md", "fix.md", "redesign.md", "review-fix.md", "review.md", "ui-review.md"})
        for name, texts in released.items():
            self.assertTrue(all(len(text) == 64 for text in texts), name)
            self.assertEqual(len(texts), len(set(texts)), name)

    def test_unshipped_prompt_texts_do_not_count_as_released(self):
        released = json.loads((ROOT / "chain/prompts-released.json").read_text())
        unshipped = {
            "addendum.md": {"9017186d92781001817dee0527f14b13e1f3375200212933263471182e113a24"},
            "build.md": {"bc90924751414b3f42e2ddb96fe03bd481162838bd108c47a001233512f9c183"},
            "field-guide.md": {"7e7a26d73576b5d35b14e9a753c58f8e89f9510859254a8c03ea0b3e3dce0a3a"},
            "fix.md": {
                "00e2927bf04d22ce44225ba43e66ca99a3a92e2080132f7489cab2c94f687199",
                "319e8f3699dfac8318c325521db96a5f9011a5b6df681e30816585fa4a75b5f7",
            },
            "redesign.md": {
                "1308357bf21c4495bb8470b311407dbf3bbd5d263854d7d5e3bf327ac1b1d36f",
                "7af9f21da841400f84ca6d551403fa2e1eabc26c13eec593a91e3ae12b534f9c",
                "f3c4be2cbe9fbff6641d29a5fca119a12c90d61bda17680bc066a71d8077cb4e",
            },
            "review.md": {
                "08877783e87863b931e91c289b4e3aa03f6ae8911d72a11e58db0338cd35009c",
                "35fb4cb43b2f61f6376c3ce07ccf3217d2a1f5c88f56e9fa84da772f65f06197",
                "86d83201e5768c2ffc0218719e689a63a6d32253e220874acfb0c2303f8e5614",
                "a226e16bd79df399eccf7a18be6bdcfef8980969de6223904253ee9a5ac7833f",
                "afe898ea06d1c4c4e5b186ebe683821e041b40b3282edd984d27fb5c1008962e",
            },
            "ui-review.md": {
                "18d1db14804ab6f14e23786de8c14c16d0b7a2de35c147c4dbe144f3ef35e214",
                "4823993283b0a5a226e185ba43c3b5e325264a2a2c64a38d0b0c623dfd4f35af",
                "96076b8f688585f5ba12c2826b70d084b51bc84fdc25403c746a8a669b54410c",
            },
        }
        for name, digests in unshipped.items():
            self.assertFalse(digests.intersection(released[name]), name)


if __name__ == "__main__":
    unittest.main()
