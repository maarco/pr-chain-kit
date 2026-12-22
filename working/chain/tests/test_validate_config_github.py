"""Opt-in GitHub issue field validation stays offline by default and checks every paginated field."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROPOSED = ROOT / "docs" / "specs" / "github-coordination" / "proposed"
CLI = "from pr_chain_kit.cli import main; main()"


def page(nodes, *, has_next=False, cursor=None):
    return {"data": {"repository": {"issueFields": {
        "nodes": nodes,
        "pageInfo": {"hasNextPage": has_next, "endCursor": cursor},
    }}}}


def field(name, database_id, data_type):
    return {"name": name, "fullDatabaseId": database_id, "dataType": data_type}


class ValidateConfigGithubTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="validate-config-github-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.config_dir = self.root / "config"
        shutil.copytree(PROPOSED, self.config_dir)
        self.manifest = self.config_dir / "config.example.json"
        self.settings_path = self.config_dir / "settings.json"
        self.github_path = self.config_dir / "github.json"
        self.calls_path = self.root / "calls.jsonl"
        self.response_path = self.root / "response.json"
        self.settings = json.loads(self.settings_path.read_text(encoding="utf-8"))
        self.settings["repo"]["slug"] = "configured/repository"

        self.fake_bin = self.root / "bin"
        self.fake_bin.mkdir()
        self.fake_gh = self.root / "fake-gh"
        self.fake_gh.write_text(
            f"#!{sys.executable}\n"
            "import json, os, sys\n"
            "args = sys.argv[1:]\n"
            "with open(os.environ['FAKE_GH_CALLS'], 'a', encoding='utf-8') as f:\n"
            "    f.write(json.dumps(args) + '\\n')\n"
            "if args[:2] == ['auth', 'token']:\n"
            "    raise SystemExit(1)\n"
            "if args[:4] != ['api', 'graphql', '--paginate', '--slurp']:\n"
            "    print('unexpected non-read command', file=sys.stderr)\n"
            "    raise SystemExit(91)\n"
            "if os.environ.get('FAKE_GH_FAIL'):\n"
            "    print('ghp_12345678901234567890123456789012', file=sys.stderr)\n"
            "    raise SystemExit(1)\n"
            "print(open(os.environ['FAKE_GH_RESPONSE'], encoding='utf-8').read())\n",
            encoding="utf-8",
        )
        self.fake_gh.chmod(0o755)
        self.settings["tools"] = {**self.settings.get("tools", {}), "gh": str(self.fake_gh)}
        self._write_settings()
        self._write_response([page([])])

    def _write_settings(self):
        self.settings_path.write_text(json.dumps(self.settings), encoding="utf-8")

    def _write_github(self, github):
        self.github_path.write_text(json.dumps(github), encoding="utf-8")

    def _write_response(self, pages):
        self.response_path.write_text(json.dumps(pages), encoding="utf-8")

    def run_cli(self, *args, extra_env=None):
        env = {key: value for key, value in os.environ.items()
               if not key.startswith(("KIT_", "PR_CHAIN_", "GH_", "GITHUB_"))}
        env.update({
            "PATH": str(self.fake_bin),
            "PR_CHAIN_CONFIG": str(self.manifest),
            "PR_CHAIN_STATE_DIR": str(self.root / "state"),
            "FAKE_GH_CALLS": str(self.calls_path),
            "FAKE_GH_RESPONSE": str(self.response_path),
        })
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            [sys.executable, "-B", "-c", CLI, "validate-config", str(self.manifest), *args],
            cwd=ROOT, env=env, text=True, capture_output=True, timeout=30, check=False,
        )

    def calls(self):
        if not self.calls_path.exists():
            return []
        return [json.loads(line) for line in self.calls_path.read_text(encoding="utf-8").splitlines()]

    def api_calls(self):
        return [call for call in self.calls() if call[:2] == ["api", "graphql"]]

    def test_offline_validation_does_not_call_gh_and_keeps_existing_output(self):
        result = self.run_cli()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Valid shared configuration:", result.stdout)
        self.assertNotIn("GitHub issue fields", result.stdout)
        self.assertEqual(self.calls(), [])

    def test_lists_fields_when_mappings_are_null_and_reads_later_page(self):
        self._write_response([
            page([field("Summary", "1001", "TEXT")], has_next=True, cursor="cursor-1"),
            page([field("Effort", 1002, "NUMBER")]),
        ])
        result = self.run_cli("--github-fields")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('"Summary" | text | id 1001', result.stdout)
        self.assertIn('"Effort" | number | id 1002', result.stdout)
        self.assertIn("No non-null GitHub issue field ID mappings are configured; catalog only.", result.stdout)
        calls = self.api_calls()
        self.assertEqual(len(calls), 1)
        self.assert_graphql_read_only_command(calls[0])

    def test_verifies_mapping_found_on_second_page_and_honors_effective_repo_override(self):
        github = json.loads(self.github_path.read_text(encoding="utf-8"))
        github["claim_field_id"] = 1002
        self._write_github(github)
        self._write_response([
            page([field("Summary", 1001, "TEXT")], has_next=True, cursor="cursor-1"),
            page([field("Claim ID (UTC ms)", "1002", "TEXT")]),
        ])
        result = self.run_cli("--github-fields", extra_env={"KIT_REPO": "override/effective-repo"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("GitHub issue fields for override/effective-repo:", result.stdout)
        self.assertIn('Verified github.claim_field_id=1002 -> "Claim ID (UTC ms)" (text)', result.stdout)
        call = self.api_calls()[0]
        self.assertIn("owner=override", call)
        self.assertIn("name=effective-repo", call)
        self.assert_graphql_read_only_command(call)

    def test_reports_unavailable_id_and_mismatched_type(self):
        github = json.loads(self.github_path.read_text(encoding="utf-8"))
        github["claim_field_id"] = 1002
        github["worker_field_id"] = 1003
        self._write_github(github)
        self._write_response([page([
            field("Effort", 1002, "NUMBER"),
        ])])
        result = self.run_cli("--github-fields")
        self.assertEqual(result.returncode, 1)
        self.assertIn('"Effort" | number | id 1002', result.stdout)
        self.assertIn("claim_field_id=1002 maps to \"Effort\" (number), expected text", result.stderr)
        self.assertIn("worker_field_id=1003 is unavailable", result.stderr)

    def test_graphql_schema_and_repo_failures_are_nonzero_without_printing_secrets(self):
        self._write_response([{"errors": [{"message": "field not found"}], "data": None}])
        result = self.run_cli("--github-fields")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("schema or repository access error", result.stderr)

        self.calls_path.unlink()
        result = self.run_cli("--github-fields", extra_env={"FAKE_GH_FAIL": "1"})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("check gh login and repository visibility", result.stderr)
        self.assertNotIn("ghp_12345678901234567890123456789012", result.stderr + result.stdout)

    def test_bad_config_stops_before_github_and_option_is_exact(self):
        github = json.loads(self.github_path.read_text(encoding="utf-8"))
        github["claim_field_id"] = 1002
        github["worker_field_id"] = 1002
        self._write_github(github)
        result = self.run_cli("--github-fields")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("GitHub field IDs must be distinct", result.stderr)
        self.assertEqual(self.calls(), [])

        result = self.run_cli("--unknown")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("usage: pr-chain validate-config FILE [--github-fields]", result.stderr)
        self.assertEqual(self.calls(), [])

    def assert_graphql_read_only_command(self, args):
        self.assertEqual(args[:4], ["api", "graphql", "--paginate", "--slurp"])
        query = next(arg.removeprefix("query=") for arg in args if arg.startswith("query="))
        self.assertIn("$endCursor: String", query)
        self.assertIn("issueFields(first: 100, after: $endCursor)", query)
        for type_name in ("IssueFieldNumber", "IssueFieldText", "IssueFieldMultiSelect",
                          "IssueFieldSingleSelect", "IssueFieldDate"):
            self.assertIn(f"... on {type_name}", query)
        self.assertIn("name fullDatabaseId dataType", query)
        self.assertNotIn("create", args)
        self.assertNotIn("update", args)
        self.assertNotIn("delete", args)


if __name__ == "__main__":
    unittest.main()
