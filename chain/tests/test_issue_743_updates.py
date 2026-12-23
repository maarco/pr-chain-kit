"""#743: the updater's web requests carry no token, so they have GitHub's limit for an address and a line of their own. They are
counted there, and an update goes on when they cannot be."""
import fixture_config  # noqa: I001
import io
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[2]
HOME = pathlib.Path(tempfile.mkdtemp(prefix="gh743-updates-"))
os.environ.update(HOME=str(HOME), PR_CHAIN_STATE_DIR=str(HOME / "state"), PR_CHAIN_CONFIG=fixture_config.path())
sys.path[:0] = [str(ROOT), str(ROOT / "chain")]
import gh_line

from pr_chain_kit import updates


class Answer(io.BytesIO):
    status = 200


class Counted(unittest.TestCase):
    def setUp(self):
        os.environ["PR_CHAIN_STATE_DIR"] = str(pathlib.Path(tempfile.mkdtemp(prefix="gh743-state-")) / "state")
        self.root = pathlib.Path(os.environ["PR_CHAIN_STATE_DIR"]) / "gh-limit"

    def report(self):
        return gh_line.Line("anonymous", self.root).report()

    def test_a_check_for_a_release_is_counted(self):
        with mock.patch("urllib.request.urlopen", side_effect=[Answer(b'{"tag_name": "v1.2.3"}'), Answer(b"tar")]):
            self.assertEqual(updates.latest_release(), ("v1.2.3", b"tar"))
        report = self.report()
        self.assertEqual((report["calls"], report["running"], report["top"]), (2, 0, [("pr-chain updates api", 2)]))

    def test_a_request_that_fails_is_counted_and_ended(self):
        with mock.patch("urllib.request.urlopen", side_effect=OSError("no network")), self.assertRaisesRegex(RuntimeError, "no network"):
            updates.latest_release()
        self.assertEqual((self.report()["calls"], self.report()["running"]), (1, 0))

    def test_an_update_does_not_need_the_line(self):
        (self.root / "anonymous.line.db" / "x").mkdir(parents=True)
        with mock.patch("urllib.request.urlopen", side_effect=[Answer(b'{"tag_name": "v1.2.3"}'), Answer(b"tar")]):
            self.assertEqual(updates.latest_release(), ("v1.2.3", b"tar"))


if __name__ == "__main__":
    unittest.main()
