"""Tests for declarative release migration manifests, config probing, and comment-preserving TOML migration."""
import pathlib
import sys
import tempfile
import tomllib

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from pr_chain_kit import migrations


def write_release(base: pathlib.Path, *, manifest=None, config_py: str | None = None) -> pathlib.Path:
    rel = base / "release"
    (rel / "chain").mkdir(parents=True, exist_ok=True)
    if manifest is not None:
        import json
        (rel / "chain" / "migrations.json").write_text(json.dumps(manifest), encoding="utf-8")
    if config_py is not None:
        (rel / "chain" / "config.py").write_text(config_py, encoding="utf-8")
    return rel


def check_non_breaking_and_missing_manifest():
    with tempfile.TemporaryDirectory() as tmp:
        base = pathlib.Path(tmp)
        cfg = base / "pr-chain.toml"
        cfg.write_text('# keep comment\n[repo]\nslug = "org/app"\n\n[updates]\nenabled = false\n', encoding="utf-8")

        # Missing manifest is treated as non-breaking for compatibility with older release archives.
        rel_empty = write_release(base / "r1")
        plan = migrations.plan_migration("v0.1.0", "v0.2.0", rel_empty, cfg)
        assert plan["breaking"] is False and plan["requires_action"] is False, plan
        assert plan["changes"] == [] and plan["features"] == [], plan

        # Manifest with optional features and notes only is still non-breaking.
        manifest = {
            "schema_version": 1,
            "releases": [
                {
                    "version": "0.2.0",
                    "breaking": False,
                    "summary": "Background release checks",
                    "notes": ["Board now notifies when a release is ready."],
                    "features": [
                        {
                            "id": "check-interval",
                            "title": "Release check interval (hours)",
                            "description": "How often managed loops check for releases.",
                            "key": "updates.check_interval_hours",
                            "type": "number",
                            "default": 6,
                        }
                    ],
                    "changes": [],
                }
            ],
        }
        rel_minor = write_release(base / "r2", manifest=manifest)
        plan = migrations.plan_migration("v0.1.0", "v0.2.0", rel_minor, cfg)
        assert plan["breaking"] is False and plan["requires_action"] is False, plan
        assert plan["summary"] == "Background release checks", plan
        assert plan["notes"] == ["Board now notifies when a release is ready."], plan
        assert len(plan["features"]) == 1 and plan["features"][0]["default"] == 6, plan


def check_multi_hop_and_when_present_breaking_changes():
    with tempfile.TemporaryDirectory() as tmp:
        base = pathlib.Path(tmp)
        manifest = {
            "schema_version": 1,
            "releases": [
                {
                    "version": "0.2.0",
                    "breaking": False,
                    "summary": "Minor polish",
                    "notes": ["Improved board latency."],
                    "changes": [
                        {
                            "id": "legacy-mode",
                            "kind": "rename",
                            "breaking": True,
                            "title": "Rename [land] legacy_mode to mode",
                            "description": "legacy_mode was removed; choose pr or batch.",
                            "old_key": "land.legacy_mode",
                            "key": "land.mode",
                            "type": "select",
                            "options": ["pr", "batch"],
                            "default": "pr",
                            "required": True,
                            "when_present": True,
                        }
                    ],
                },
                {
                    "version": "0.3.0",
                    "breaking": True,
                    "summary": "Required runner mode",
                    "notes": ["Explicit runner backend is now required."],
                    "changes": [
                        {
                            "id": "runner-backend",
                            "kind": "required",
                            "breaking": True,
                            "title": "Select runner backend",
                            "description": "Set [runner] backend explicitly.",
                            "key": "runner.backend",
                            "type": "select",
                            "options": ["local", "ssh"],
                            "default": "local",
                            "required": True,
                        }
                    ],
                },
            ],
        }
        rel = write_release(base / "r", manifest=manifest)

        # Upgrading 0.1.0 -> 0.2.0 without land.legacy_mode does NOT trigger when_present change.
        cfg_clean = base / "clean.toml"
        cfg_clean.write_text('[repo]\nslug = "org/app"\n', encoding="utf-8")
        plan_clean = migrations.plan_migration("v0.1.0", "v0.2.0", rel, cfg_clean)
        assert plan_clean["breaking"] is False and plan_clean["changes"] == [], plan_clean

        # Upgrading 0.1.0 -> 0.2.0 WITH land.legacy_mode triggers the breaking rename and preserves value.
        cfg_legacy = base / "legacy.toml"
        cfg_legacy.write_text('[repo]\nslug = "org/app"\n\n[land]\nlegacy_mode = "batch"\n', encoding="utf-8")
        plan_legacy = migrations.plan_migration("v0.1.0", "v0.2.0", rel, cfg_legacy)
        assert plan_legacy["breaking"] is True and len(plan_legacy["changes"]) == 1, plan_legacy
        assert plan_legacy["changes"][0]["current_value"] == "batch", plan_legacy["changes"][0]
        assert plan_legacy["changes"][0]["suggested_value"] == "batch", plan_legacy["changes"][0]

        # Multi-hop 0.1.0 -> 0.3.0 collects BOTH 0.2.0 and 0.3.0 changes and notes.
        plan_hop = migrations.plan_migration("v0.1.0", "v0.3.0", rel, cfg_legacy)
        assert plan_hop["breaking"] is True
        assert [c["id"] for c in plan_hop["changes"]] == ["legacy-mode", "runner-backend"], plan_hop["changes"]
        assert len(plan_hop["notes"]) == 2, plan_hop["notes"]


def check_major_bump_and_config_probe_guards():
    with tempfile.TemporaryDirectory() as tmp:
        base = pathlib.Path(tmp)
        cfg = base / "pr-chain.toml"
        cfg.write_text('[repo]\nslug = "org/app"\n[limits]\nmax_rounds = 4\n', encoding="utf-8")

        # Major bump v0.9.0 -> v1.0.0 is always treated as breaking even with empty manifest.
        rel_major = write_release(base / "major")
        plan_major = migrations.plan_migration("v0.9.0", "v1.0.0", rel_major, cfg)
        assert plan_major["breaking"] is True and plan_major["major_bump"] is True, plan_major

        # Config probe failing in staged config.py marks upgrade breaking even on minor bump.
        strict_cfg_py = (
            "import os, tomllib\n"
            "from pathlib import Path\n"
            "def configure_standalone():\n"
            "    data = tomllib.loads(Path(os.environ['PR_CHAIN_CONFIG']).read_text(encoding='utf-8'))\n"
            "    if 'required_token_policy' not in data.get('agent', {}):\n"
            "        raise SystemExit('pr-chain.toml [agent].required_token_policy is now required')\n"
        )
        rel_probe = write_release(base / "probe", config_py=strict_cfg_py)
        plan_probe = migrations.plan_migration("v0.1.0", "v0.2.0", rel_probe, cfg)
        assert plan_probe["breaking"] is True, plan_probe
        assert "required_token_policy" in (plan_probe["config_error"] or ""), plan_probe


def check_preview_and_apply_preserves_comments_and_creates_backup():
    with tempfile.TemporaryDirectory() as tmp:
        base = pathlib.Path(tmp)
        cfg = base / "pr-chain.toml"
        original = (
            "# Operator header comment\n"
            "[repo]\n"
            'slug = "org/app"\n'
            "\n"
            "[land]\n"
            "# keep my note\n"
            'legacy_mode = "batch"\n'
            "max_base_age_hours = 24\n"
            "\n"
            "[updates]\n"
            "enabled = true\n"
        )
        cfg.write_text(original, encoding="utf-8")
        cfg.chmod(0o600)

        strict_cfg_py = (
            "import os, tomllib\n"
            "from pathlib import Path\n"
            "def configure_standalone():\n"
            "    data = tomllib.loads(Path(os.environ['PR_CHAIN_CONFIG']).read_text(encoding='utf-8'))\n"
            "    land = data.get('land', {})\n"
            "    if 'legacy_mode' in land:\n"
            "        raise SystemExit('legacy_mode is removed')\n"
            "    if land.get('mode') not in ('pr', 'batch'):\n"
            "        raise SystemExit('land.mode must be pr or batch')\n"
        )
        manifest = {
            "schema_version": 1,
            "releases": [
                {
                    "version": "0.2.0",
                    "breaking": True,
                    "summary": "Migrate land mode",
                    "changes": [
                        {
                            "id": "legacy-mode",
                            "kind": "rename",
                            "breaking": True,
                            "title": "Rename land.legacy_mode to land.mode",
                            "description": "Use mode = pr or batch.",
                            "old_key": "land.legacy_mode",
                            "key": "land.mode",
                            "type": "select",
                            "options": ["pr", "batch"],
                            "default": "pr",
                            "required": True,
                            "when_present": True,
                        }
                    ],
                    "features": [
                        {
                            "id": "check-hours",
                            "title": "Check interval hours",
                            "description": "Release check frequency.",
                            "key": "updates.check_interval_hours",
                            "type": "number",
                            "default": 6,
                        }
                    ],
                }
            ],
        }
        rel = write_release(base / "rel", manifest=manifest, config_py=strict_cfg_py)

        # Invalid select option fails validation without writing.
        bad = migrations.preview_migration("v0.1.0", "v0.2.0", rel, cfg, {"legacy-mode": "invalid"})
        assert bad["valid"] is False and "legacy-mode" in bad["errors"], bad

        # Valid preview produces unified diff and passes staged config probe without mutating file.
        good = migrations.preview_migration(
            "v0.1.0", "v0.2.0", rel, cfg, {"legacy-mode": "batch", "check-hours": 4}
        )
        assert good["valid"] is True and good["config_error"] is None, good
        assert "legacy_mode" in good["diff"] and 'mode = "batch"' in good["diff"], good["diff"]
        assert cfg.read_text(encoding="utf-8") == original, "preview must not touch config"

        # Apply writes timestamped backup, updates atomically, preserves comments and 0o600 permissions.
        applied = migrations.apply_migration(
            "v0.1.0", "v0.2.0", rel, cfg, {"legacy-mode": "batch", "check-hours": 4}
        )
        backup = pathlib.Path(applied["backup"])
        assert backup.is_file() and backup.read_text(encoding="utf-8") == original, applied
        assert (backup.stat().st_mode & 0o777) == 0o600
        assert (cfg.stat().st_mode & 0o777) == 0o600
        updated_text = cfg.read_text(encoding="utf-8")
        assert "# Operator header comment" in updated_text and "# keep my note" in updated_text, updated_text
        parsed = tomllib.loads(updated_text)
        assert parsed["land"] == {"mode": "batch", "max_base_age_hours": 24}, parsed
        assert parsed["updates"] == {"enabled": True, "check_interval_hours": 4}, parsed

        # Post-migration plan is now clean (config probe passes and old_key is gone).
        after_plan = migrations.plan_migration("v0.1.0", "v0.2.0", rel, cfg)
        assert after_plan["config_error"] is None and after_plan["changes"] == [], after_plan


def check_release_level_breaking_flag_honored_with_nonempty_changes():
    with tempfile.TemporaryDirectory() as tmp:
        base = pathlib.Path(tmp)
        cfg = base / "pr-chain.toml"
        cfg.write_text('[repo]\nslug = "org/app"\n', encoding="utf-8")
        manifest = {
            "schema_version": 1,
            "releases": [
                {
                    "version": "0.2.0",
                    "breaking": True,
                    "summary": "Release with non-config breaking behavior and a satisfied non-breaking change entry",
                    "notes": ["Review runtime behavior changes before upgrading."],
                    "changes": [
                        {
                            "id": "repo-slug-check",
                            "kind": "required",
                            "breaking": False,
                            "title": "Ensure repo.slug is present",
                            "key": "repo.slug",
                            "type": "string",
                            "required": True,
                        }
                    ],
                }
            ],
        }
        rel = write_release(base / "rel", manifest=manifest)
        plan = migrations.plan_migration("v0.1.0", "v0.2.0", rel, cfg)
        assert plan["breaking"] is True and plan["requires_action"] is True, plan


def check_edit_preserves_toml_dates_and_times():
    metadata = (
        "[metadata]\n"
        "checked_at = 2025-04-03T12:30:00Z  # keep UTC\n"
        "local = 2025-04-03T12:30:00\n"
        "day = 2025-04-03\n"
        "start = 12:30:00\n"
    )
    original = '[settings]\nmode = "old"\n' + metadata
    updated = migrations.edit_toml_text(original, set_values={"settings.mode": "new"})
    assert updated == '[settings]\nmode = "new"\n' + metadata


def check_malformed_toml_refused():
    original = 'land = "not-a-table"\n'
    try:
        migrations.edit_toml_text(original, set_values={"land.mode": "batch"})
    except ValueError:
        pass
    else:
        raise AssertionError("editing a malformed TOML section must fail closed with ValueError")


def main():
    check_non_breaking_and_missing_manifest()
    check_multi_hop_and_when_present_breaking_changes()
    check_major_bump_and_config_probe_guards()
    check_preview_and_apply_preserves_comments_and_creates_backup()
    check_release_level_breaking_flag_honored_with_nonempty_changes()
    check_edit_preserves_toml_dates_and_times()
    check_malformed_toml_refused()
    print("upgrade migrations: manifest/multi-hop/probe/preview/apply/backup/refusal: ok")


if __name__ == "__main__":
    main()
