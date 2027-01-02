"""Split configuration uses the same files in the CLI and board."""
import json
import os
import subprocess
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
import config
import shared_config


class TestManifest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name).resolve()
        # Build a portable manifest from shipped assets. The examples directory is
        # not required for this test in an installed package.
        self.manifest = self.dir / "config.json"
        files = {name: name + ".json" for name in shared_config.SECTIONS}
        self.write("config", {"schema_version": 1, "files": files})
        shutil.copytree(ROOT / "chain/prompts", self.dir / "prompts")
        self.write("prompts", {"templates": {f.stem: "prompts/" + f.name for f in (self.dir / "prompts").glob("*.md")},
                               "project_field_guide": "prompts/field-guide.md"})
        commands = {"example": "runner <brief.md>"}
        roles = dict.fromkeys(shared_config.ROLES, "cmd:example")
        self.write("models", {"role_models": roles, "commands": commands, "profiles": {"example": roles}})
        self.write("approval", {"agent_screenshot_approval": {"enabled": False}})
        self.write("security", {"publish_fencing": "controlled_publisher", "worker": {"direct_github_mutations": False,
                   "publisher_credentials_visible": False}, "publisher": {"require_current_generation": True,
                   "record_intent_before_non_ref_write": True, "reconcile_in_flight_before_transfer": True}})
        environments = json.loads((ROOT / "docs/specs/github-coordination/proposed/environments.json").read_text())
        environments["discovery"]["enabled"] = False
        self.write("environments", environments)
        self.write("github", json.loads((ROOT / "docs/specs/github-coordination/proposed/github.json").read_text()))
        flow = json.loads((ROOT / "docs/specs/github-coordination/proposed/workflow.json").read_text())
        flow.update(ownership_verification={"wait_seconds": 10},
                    parallel_services={"heartbeat": {"interval_seconds": 900, "missed_before_stale": 3},
                                       "checkpoint": {"interval_seconds": 900}})
        self.write("workflow", flow)
        self.write("settings", {"repo": {"slug": "sample/example"}, "updates": {"enabled": True},
                                "paths": {"work": str(self.dir / "work"), "worktree_root": str(self.dir / "wt")}})
        env = patch.dict(os.environ, {"PR_CHAIN_CONFIG": str(self.manifest)}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        # configure_standalone() sets these module globals and fills CFG in place: put back what was there before this test.
        state = {name: getattr(config, name) for name in ("SHARED_CONFIG", "SHARED_PATHS", "SHARED_PROMPTS", "CFG_PATH",
                                                          "FLOW_FILE", "PROMPTS_USER", "CONFIGURED")}
        self.addCleanup(self._restore_config, state, dict(vars(config.CFG)))

    def _restore_config(self, state, cfg_fields):
        for name, value in state.items():
            setattr(config, name, value)
        vars(config.CFG).clear()
        vars(config.CFG).update(cfg_fields)

    def write(self, name, value):
        (self.dir / (name + ".json")).write_text(json.dumps(value))

    def test_entry_point_loads_manifest_and_settings(self):
        cfg = config.configure_standalone()
        self.assertEqual(cfg.slug, "sample/example")
        self.assertEqual(config.FLOW_FILE, self.dir / "workflow.json")
        self.assertEqual(cfg.models_file, self.dir / "models.json")
        self.assertEqual(config.load_flow()["agent_calls"]["escalate"], -1)
        self.assertEqual(config.prompt_file("build.md"), config.PROMPTS_BASE / "build.md", "nobody edited the copy (#1041)")
        self.assertEqual(config.prompt_copy("build.md"), self.dir / "prompts/build.md")
        self.assertTrue(config.updates_enabled())
        self.write("settings", {"updates": {"enabled": False}})
        self.assertFalse(config.updates_enabled())

    def test_current_prompt_copies_use_the_installed_text(self):
        config.configure_standalone()
        for name in ("build.md", "review.md"):
            with self.subTest(name=name):
                self.assertEqual(config.prompt_file(name), config.PROMPTS_BASE / name,
                                 "an unchanged prompt copy follows the installed release")

    def test_saved_manifest_allows_prompt_added_to_new_kit(self):
        updated_kit = self.dir / "updated-kit"
        updated_kit.mkdir()
        shutil.copyfile(ROOT / "chain/flow.json", updated_kit / "flow.json")
        shutil.copytree(ROOT / "chain/prompts", updated_kit / "prompts")
        (updated_kit / "prompts/added-after-config-save.md").write_text("New prompt\n", encoding="utf-8")

        with patch.object(shared_config, "__file__", str(updated_kit / "shared_config.py")):
            sections, _, prompts, _ = shared_config.load_manifest(self.manifest)

        self.assertNotIn("added-after-config-save", sections["prompts"]["templates"])
        self.assertTrue(prompts["build.md"].is_file())

    def test_reject_runtime_budget_errors_before_dispatch(self):
        original = (self.dir / "workflow.json").read_text()
        for section, key, bad in (
            ("limits", "agent_timeout_minutes", -1),
            ("limits", "rest_stop", {}),
            ("limits", "prs_at_once", {"value": True}),
            ("limits", "rest_hours_max", {"value": "0.25"}),
            ("agent_calls", "escalate", -2),
            ("agent_calls", "gate", float("inf")),
        ):
            with self.subTest(section=section, key=key):
                workflow = json.loads(original)
                if bad is None:
                    del workflow[section][key]
                else:
                    workflow[section][key] = bad
                self.write("workflow", workflow)
                with self.assertRaisesRegex(ValueError, key):
                    shared_config.load_manifest(self.manifest)

    def test_ownership_wait_rejects_delay_beyond_runtime_sleep_limit(self):
        workflow = json.loads((self.dir / "workflow.json").read_text())
        workflow["ownership_verification"]["wait_seconds"] = 1e100
        self.write("workflow", workflow)

        with self.assertRaisesRegex(ValueError, "workflow.ownership_verification.wait_seconds"):
            shared_config.load_manifest(self.manifest)

    def test_missing_workflow_limit_uses_current_default(self):
        workflow = json.loads((self.dir / "workflow.json").read_text())
        default_limits = json.loads((ROOT / "chain/flow.json").read_text())["limits"]
        del workflow["limits"]["max_rounds"]
        self.write("workflow", workflow)

        config.configure_standalone()

        self.assertEqual(config.SHARED_CONFIG["workflow"]["limits"]["max_rounds"], default_limits["max_rounds"])

    def test_large_workflow_limit_is_reported_without_traceback(self):
        workflow = json.loads((self.dir / "workflow.json").read_text())
        workflow["limits"]["max_rounds"]["value"] = 10**1000
        self.write("workflow", workflow)

        result = subprocess.run(
            [sys.executable, "-B", str(ROOT / "bin/pr-chain-check-config"), str(self.manifest)],
            text=True,
            capture_output=True,
            check=False,
        )

        self.assertEqual(result.returncode, 1)
        self.assertIn("Configuration check failed: workflow.limits.max_rounds", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_large_base_age_is_rejected_as_config_error(self):
        settings = json.loads((self.dir / "settings.json").read_text())
        settings.setdefault("land", {})["max_base_age_hours"] = 10**1000
        self.write("settings", settings)

        with self.assertRaisesRegex(SystemExit, r"settings \[land\] max_base_age_hours"):
            config.configure_standalone()

    def test_environment_discovery_configuration_is_validated_before_git(self):
        supported = json.loads((ROOT / "docs/specs/github-coordination/proposed/environments.json").read_text())
        supported["discovery"]["enabled"] = False
        self.write("environments", supported)
        config.configure_standalone()
        self.assertFalse(config.SHARED_CONFIG["environments"]["discovery"]["enabled"])

        supported["discovery"]["enabled"] = True
        self.write("environments", supported)
        config.configure_standalone()
        self.assertTrue(config.SHARED_CONFIG["environments"]["discovery"]["enabled"])

        supported["discovery"]["registry"].update(
            ref="refs/heads/pr-chain-discovery/example", file="state/environments.json"
        )
        self.write("environments", supported)
        config.configure_standalone()

        # Discovery can be intentionally disabled without retaining write-target
        # details that the runtime will not read or write.
        self.write("environments", {"discovery": {"enabled": False}})
        config.configure_standalone()

        cases = [
            ({}, "environments.discovery"),
            ([], "environments"),
            ({"discovery": []}, "environments.discovery"),
            ({"discovery": {"enabled": "false"}}, "environments.discovery.enabled"),
            ({"discovery": {"enabled": 0}}, "environments.discovery.enabled"),
            ({"discovery": {"enabled": True}}, "environments.discovery.registry"),
            ({"discovery": {"enabled": True, "registry": []}}, "environments.discovery.registry"),
            ({"discovery": {"enabled": True, "registry": {"file": "environments.json"}}},
             "environments.discovery.registry.ref"),
            ({"discovery": {"enabled": True, "registry": {"ref": "refs/heads/pr-chain-state/environments"}}},
             "environments.discovery.registry.file"),
            ({"discovery": {"enabled": True, "registry": {"ref": 1, "file": "environments.json"}}},
             "environments.discovery.registry.ref"),
            ({"discovery": {"enabled": True, "registry": {"ref": "refs/heads/main",
                                                               "file": "environments.json"}}},
             "dedicated discovery ref"),
            ({"discovery": {"enabled": True, "registry": {"ref": "refs/heads/pr-chain-state/environments",
                                                               "file": "../environments.json"}}},
             "safe repository-relative path"),
            ({"discovery": {"enabled": True, "registry": {"ref": "refs/heads/pr-chain-state/environments",
                                                               "file": 17}}},
             "safe repository-relative path"),
            ({"discovery": {"enabled": False, "registry": []}}, "environments.discovery.registry"),
        ]
        for value, message in cases:
            with self.subTest(environments=value):
                self.write("environments", value)
                with (
                    patch("subprocess.run", side_effect=AssertionError("Git was called")),
                    self.assertRaisesRegex(SystemExit, message),
                ):
                    config.configure_standalone()

    def test_environment_register_uses_the_same_policy_validation_before_git(self):
        from unittest.mock import Mock

        from shared_environments import _register

        self.write("environments", {"discovery": {"enabled": True, "registry": {
            "ref": "refs/heads/main", "file": "environments.json"
        }}})
        store = Mock()
        with self.assertRaisesRegex(ValueError, "dedicated discovery ref"):
            _register(store, "sample/example", "environment-a", self.dir / "environments.json",
                      now_ms=1, refresh_seconds=1, stale_after_seconds=2, policy_sha256=None)
        store.read_ref.assert_not_called()

    def test_old_external_workflow_gains_contention_routes_without_changing_error_route(self):
        flow = shared_config.read_object(self.dir / "workflow.json")
        next_ = flow["nodes"]["shared_pick_issue"]["next"]
        next_.pop("unavailable")
        next_.pop("unresolved")
        self.write("workflow", flow)

        config.configure_standalone()
        upgraded = config.SHARED_CONFIG["workflow"]["nodes"]["shared_pick_issue"]["next"]
        self.assertEqual(upgraded["unavailable"], "CLAIMED")
        self.assertEqual(upgraded["unresolved"], "RECOVERY-RETRY")
        self.assertEqual(upgraded["error"], "ERROR")

    def test_custom_graph_without_issue_picker_has_no_picker_route_contract(self):
        flow = {
            "start": "shared_intake_stop",
            "nodes": {
                "shared_intake_stop": {
                    "do": "stop_file",
                    "next": {"stop": "STOPPED", "go": "IDLE"},
                },
            },
            "end_states": {
                "STOPPED": {"group": "stopped", "means": "stop"},
                "IDLE": {"group": "waiting", "exit_by": "next lap"},
            },
        }
        with self.assertRaises(ValueError) as raised:
            shared_config.validate_workflow(flow)
        self.assertNotIn("shared_pick_issue.unavailable", str(raised.exception))
        self.assertNotIn("shared_pick_issue.unresolved", str(raised.exception))

    def test_node_model_and_stage_references_are_resolved(self):
        from types import SimpleNamespace

        import chain_engine
        import shared_steps

        flow = shared_config.read_object(self.dir / "workflow.json")
        node = flow["nodes"]["review"]
        node["settings"].update(model_role="escalate", state_label="audit")
        self.write("workflow", flow)
        config.configure_standalone()
        args = SimpleNamespace(escalate_model="cmd:chosen-escalation", review_model="cmd:usual-review")
        self.assertEqual(chain_engine.stage_arguments(args, node).review_model, "cmd:chosen-escalation")
        self.assertEqual(args.review_model, "cmd:usual-review")
        from unittest.mock import Mock
        owner = SimpleNamespace(resource="pr", generation="g", run_id="r", supervisor=None,
                                authority=SimpleNamespace(verify=Mock(return_value=True)))
        ctx = SimpleNamespace(node="review", pc=SimpleNamespace(DRY=False), counts={},
                              shared=SimpleNamespace(owner=owner, config=config.SHARED_CONFIG))
        with patch.object(shared_steps, "_visibility") as visibility:
            self.assertTrue(shared_steps.before_node(ctx, node))
            self.assertEqual(visibility.call_args.kwargs["stage"], "audit")
        for key in ("model_role", "state_label"):
            with self.subTest(key=key), patch.dict(node["settings"], {key: "missing"}):
                self.write("workflow", flow)
                with self.assertRaisesRegex(SystemExit, key):
                    config.configure_standalone()

    def test_bypass_after_claim_is_rejected_on_load(self):
        flow = shared_config.read_object(self.dir / "workflow.json")
        flow["nodes"]["shared_claim"]["next"]["issue_acquired"] = "shared_build"
        self.write("workflow", flow)
        with self.assertRaisesRegex(SystemExit, "without a verified issue"):
            config.configure_standalone()

    def test_checkpoint_identity_follows_policy_and_prompt_contents_across_hosts(self):
        from copy import deepcopy

        from shared_steps import checkpoint_config_version

        sections, _, prompts, guide = shared_config.load_manifest(self.manifest)
        manifest = deepcopy(sections)
        prompts["review.md"] = self.dir / "prompts/review.md"  # this test edits it: the copy, never the kit's own file
        with patch.object(config, "SHARED_PROMPTS", prompts), patch.object(config.CFG, "field_guide", guide):
            original = checkpoint_config_version(manifest)
            settings = manifest["settings"]
            settings["paths"] = {"work": "/another/installation"}
            settings["repo"]["checkout"] = "/another/checkout"
            settings["tools"] = {"gh": "/bin/gh"}
            settings["runner"] = {"type": "host"}
            manifest["environments"]["records"] = [{"id": "new-worker"}]
            self.assertEqual(checkpoint_config_version(manifest), original)
            settings["repo"]["default_branch"] = "release"
            self.assertNotEqual(checkpoint_config_version(manifest), original)
            del settings["repo"]["default_branch"]
            with patch.dict(manifest["approval"], {"agent_screenshot_approval": {"enabled": True}}):
                self.assertNotEqual(checkpoint_config_version(manifest), original)
            review = prompts["review.md"]
            review.write_text(review.read_text() + "\nChanged reviewer instructions\n")
            self.assertNotEqual(checkpoint_config_version(manifest), original)
        self.assertEqual(sections["settings"]["repo"], {"slug": "sample/example"})

    def test_verifier_cannot_be_reached_from_intake_without_acquisition(self):
        flow = shared_config.read_object(self.dir / "workflow.json")
        flow["nodes"]["shared_pick_issue"]["next"]["picked"] = "shared_issue_verify"
        self.write("workflow", flow)
        with self.assertRaisesRegex(SystemExit, "shared_issue_verify: reached with selected"):
            config.configure_standalone()

    def test_update_toggle_uses_settings_target_in_manifest(self):
        sys.path.insert(0, str(ROOT))
        self.addCleanup(sys.path.remove, str(ROOT))
        from pr_chain_kit import updates

        before = shared_config.read_object(self.dir / "settings.json")
        manifest = self.manifest.read_bytes()
        with patch("pr_chain_kit.cli.shared_config_module", return_value=shared_config):
            updates.set_enabled(False)
        expected = {**before, "updates": {"enabled": False}}
        self.assertEqual(shared_config.read_object(self.dir / "settings.json"), expected)
        self.assertEqual(self.manifest.read_bytes(), manifest)

    def test_update_toggle_rejects_non_object_without_rewriting_settings(self):
        sys.path.insert(0, str(ROOT))
        self.addCleanup(sys.path.remove, str(ROOT))
        from pr_chain_kit import updates

        target = self.dir / "settings.json"
        with patch("pr_chain_kit.cli.shared_config_module", return_value=shared_config):
            for value, enabled in ((None, True), (False, False), ([], True), ("off", False)):
                with self.subTest(value=value):
                    self.write("settings", {"updates": value})
                    before = target.read_bytes()
                    with self.assertRaisesRegex(SystemExit, r"settings\.json.*updates must be an object"):
                        updates.set_enabled(enabled)
                    self.assertEqual(target.read_bytes(), before)

    def test_checkpoint_limits_and_paths_rejected_before_a_worker_starts(self):
        flow = shared_config.read_object(self.dir / "workflow.json")
        checkpoint = flow["parallel_services"]["checkpoint"]
        for bad in ({"allow_untracked": ["../private"]}, {"max_file_bytes": 100, "max_total_bytes": 10}):
            with self.subTest(bad=bad):
                before = dict(checkpoint)
                checkpoint.update(bad)
                self.write("workflow", flow)
                with self.assertRaisesRegex(SystemExit, "checkpoint"):
                    config.configure_standalone()
                checkpoint.clear()
                checkpoint.update(before)

    def test_intake_settings_are_effective_or_required_invariants(self):
        cases = [
            ("shared_select", {"prefer": "issue"}, "shared_select.prefer"),
            ("shared_select", {"urgent_issue_priorities": ["priority/p4"]},
             "urgent_issue_priorities must be included"),
            ("shared_select", {"urgent_issue_preempts_lower_priority_pr": 1},
             "urgent_issue_preempts_lower_priority_pr must be true or false"),
            ("shared_select", {"respect_focus_and_pr_limits": False}, "respect_focus_and_pr_limits must be true"),
            ("shared_pick_issue", {"eligible_labels": ["bug"], "blocked_labels": ["bug"]},
             "eligible_labels and blocked_labels must not overlap"),
            ("shared_pick_issue", {"priority_order": ["priority/p2"]},
             "urgent_issue_priorities must be included"),
            ("shared_scout", {"max_issues_per_run": -1}, "max_issues_per_run must be a nonnegative integer"),
            ("shared_scout", {"minimum_interval_seconds": -1}, "minimum_interval_seconds must be finite and nonnegative"),
            ("shared_scout", {"prompt": "build"}, "shared_scout.prompt must be 'scout'"),
            ("shared_scout", {"new_issue_labels": ["bug"]}, "new_issue_labels must contain"),
            ("shared_scout", {"deduplicate_issue_titles": False}, "deduplicate_issue_titles must be true"),
            ("shared_scout", {"unexpected_control": True}, "unsupported keys: unexpected_control"),
        ]
        for node, changes, expected in cases:
            with self.subTest(node=node, changes=changes):
                flow = shared_config.read_object(self.dir / "workflow.json")
                flow["nodes"][node]["settings"].update(changes)
                with self.assertRaisesRegex(ValueError, expected):
                    shared_config.validate_workflow(flow)

    def test_zero_scout_budget_and_interval_and_empty_priority_policy_are_valid(self):
        flow = shared_config.read_object(self.dir / "workflow.json")
        flow["nodes"]["shared_scout"]["settings"].update(
            max_issues_per_run=0, minimum_interval_seconds=0
        )
        flow["nodes"]["shared_pick_issue"]["settings"]["priority_order"] = []
        flow["nodes"]["shared_select"]["settings"]["urgent_issue_priorities"] = []
        shared_config.validate_workflow(flow)

    def test_dependency_readiness_labels_are_validated(self):
        flow = shared_config.read_object(self.dir / "workflow.json")
        settings = flow["nodes"]["shared_pick_issue"]["settings"]
        settings.update(dependency_managed_label="managed", dependency_blocked_label="dependency-blocked")
        shared_config.validate_workflow(flow)

        for changes, expected in (
            ({"dependency_managed_label": True}, "dependency_managed_label must be a nonempty string"),
            ({"dependency_blocked_label": ""}, "dependency_blocked_label must be a nonempty string"),
            ({"dependency_blocked_label": "managed"}, "dependency-managed labels must be distinct"),
            ({"dependency_blocked_label": "status/blocked"},
             "shared_pick_issue.dependency_blocked_label cannot be a blocked label"),
        ):
            with self.subTest(changes=changes):
                invalid = shared_config.read_object(self.dir / "workflow.json")
                settings = {"dependency_managed_label": "managed", "dependency_blocked_label": "dependency-blocked"}
                settings.update(changes)
                invalid["nodes"]["shared_pick_issue"]["settings"].update(settings)
                with self.assertRaisesRegex(ValueError, expected):
                    shared_config.validate_workflow(invalid)

    def test_workflow_template_holds_issues_that_are_not_ready(self):
        blocked = shared_config.read_object(self.dir / "workflow.json")["nodes"]["shared_pick_issue"]["settings"]["blocked_labels"]
        self.assertLessEqual({"status/needs-approval", "status/needs-triage", "status/unsupported"}, set(blocked))

    def test_bad_ref_and_duplicate_key_rejected(self):
        self.write("config", {"schema_version": 1, "files": dict.fromkeys(shared_config.SECTIONS, "../outside.json")})
        with self.assertRaisesRegex(SystemExit, "outside"):
            config.configure_standalone()
        self.manifest.write_text('{"schema_version":1,"schema_version":1}')
        with self.assertRaisesRegex(SystemExit, "duplicate JSON key"):
            config.configure_standalone()

    def test_board_edit_preserves_other_sections_and_rejects_invalid_command_removal(self):
        p = self.dir / "models.json"
        shared_config.update_model_entries(p, "commands", {"second": "other <brief.md>"})
        shared_config.update_model_entries(p, "role_models", {"review": "cmd:second"})
        before = p.read_bytes()
        with self.assertRaisesRegex(ValueError, "undefined command"):
            shared_config.update_model_entries(p, "commands", {"example": None})
        self.assertEqual(p.read_bytes(), before)
        models = shared_config.read_object(p)
        self.assertEqual(models["profiles"]["example"]["review"], "cmd:example")
        self.assertEqual(models["role_models"]["review"], "cmd:second")

    def test_issue_field_mapping_rejects_boolean_id_before_matching_numeric_fields(self):
        errors = shared_config.check_github_issue_field_mappings(
            {"claim_field_id": True, "issue_field_types": {"claim": "text"}},
            [{"database_id": 1, "type": "text"}],
        )

        self.assertEqual(errors, ["github.claim_field_id must be a positive integer"])


if __name__ == "__main__":
    unittest.main()
