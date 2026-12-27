"""#946: the comment that ends a run shows no folder of the computer, and pr-chain still knows it as its own.

Real git for the claim and the real comment code; only the gh calls are a stand-in."""
import fixture_config  # noqa: I001
import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
loader = importlib.machinery.SourceFileLoader("issue946_chain", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)
import shared_visibility  # noqa: E402
from shared_authority import GitPushRefStore, ResourceIdentity, ResourceKind, SharedAuthority  # noqa: E402
from shared_steps import _visibility  # noqa: E402

FOLDER = "/home/someone/pr-chain/sample/work/prs/7"


class RunEndedComment(unittest.TestCase):
    def posted(self, message):
        """The text of the comment that `message` becomes on pull request 7."""
        scratch = tempfile.TemporaryDirectory(prefix="pr-chain-946-")
        self.addCleanup(scratch.cleanup)
        origin, clone = Path(scratch.name, "origin"), Path(scratch.name, "clone")
        for args in (("init", "--bare", origin), ("clone", origin, clone)):
            subprocess.run(["git", *map(str, args)], check=True, capture_output=True)
        authority = SharedAuthority(GitPushRefStore(clone), verify_delay_seconds=0)
        claim = authority.acquire(ResourceIdentity("sample/example", ResourceKind.PR, 7), "machine", "run")
        sent = []

        def gh(args, input=None, **_):
            if "POST" in args:
                sent.append(json.loads(input)["body"])
            answer = {"id": 1} if "POST" in args else {"login": "controller"}
            return SimpleNamespace(stdout=json.dumps(answer))

        ctx = SimpleNamespace(pc=pc, shared=SimpleNamespace(config={"github": {"stage_labels": {}}}))
        owner = SimpleNamespace(kind="pr", authority=authority, snapshot=claim)
        with patch.object(shared_visibility.github, "run", gh), patch.object(pc, "DRY", False):
            self.assertTrue(_visibility(ctx, owner, "complete:g:NO-VERDICT", message=message))
        self.assertEqual(len(sent), 1)
        return sent[0]

    def test_the_folder_stays_on_the_computer(self):
        text = self.posted(f"shared run ended with NO-VERDICT: reviewer wrote no PASS/FAIL line; see {FOLDER}")
        self.assertNotIn("someone", text)
        self.assertNotIn("/prs/7", text)
        self.assertIn("reviewer wrote no PASS/FAIL line", text)
        self.assertTrue(pc.chain_wrote(text), text)

    def test_a_message_without_a_folder_stays_as_it_is(self):
        message = "shared run ended with AWAIT-HUMAN: UI PR passed, screenshots posted"
        text = self.posted(message)
        self.assertTrue(text.startswith(message + "\n\nEnvironment `machine`"), text)
        self.assertTrue(pc.chain_wrote(text), text)


if __name__ == "__main__":
    unittest.main()
