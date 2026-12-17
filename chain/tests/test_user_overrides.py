#!/usr/bin/env python3
"""An installed kit keeps the user's changes outside the package: [limits] in the config overrides flow.json, an
edited prompt lives beside the config and wins, and the board's Save Prompt writes the user's copy, never the kit's.
Scratch dirs only."""
import json, pathlib, subprocess, sys, tempfile
import fixture_config
root = pathlib.Path(__file__).resolve().parents[2]
d = pathlib.Path(tempfile.mkdtemp(prefix="pr-chain-user-")).resolve()
settings = json.loads(pathlib.Path(fixture_config.__file__).with_name("test-settings.json").read_text())
cfg = fixture_config.make(dict(settings, limits={"prs_at_once": 7}))  # a private config folder with a [limits] override
folder = pathlib.Path(cfg).parent
(folder / "prompts" / "review.md").write_text("MINE {{CALLS_RULE}}\n")
probe = f"""
import sys, json, pathlib, importlib.machinery, importlib.util
sys.path.insert(0, {str(root / 'chain')!r})
import config
config.configure_standalone()
assert config.load_flow()["limits"]["prs_at_once"]["value"] == 7, "limits override"
assert config.prompt_file("review.md").read_text().startswith("MINE"), "edited prompt wins"
l = importlib.machinery.SourceFileLoader("board", {str(root / 'bin/pr-chain-board')!r})
b = importlib.util.module_from_spec(importlib.util.spec_from_loader("board", l)); l.exec_module(b)
kit_fix = (config.PROMPTS_BASE / "fix.md").read_text()
ok, msg = b.apply_config({{"save_prompt": {{"name": "fix.md", "text": kit_fix + "extra line\\n"}}}})
assert ok, msg
assert (pathlib.Path({str(folder)!r}) / "prompts" / "fix.md").read_text().endswith("extra line\\n"), "save writes the user copy"
assert (config.PROMPTS_BASE / "fix.md").read_text() == kit_fix, "kit copy untouched"
print("user overrides: ok")
"""
env = {"PATH": "/usr/bin:/bin", "HOME": str(d), "KIT_WORK": str(d / "work")}
r = subprocess.run([sys.executable, "-B", "-c", probe], env={**env, "PR_CHAIN_CONFIG": cfg}, capture_output=True, text=True)
print(r.stdout.strip() or r.stderr[-800:])
bad = fixture_config.make(dict(settings, limits={"not_a_limit": 1}))
r2 = subprocess.run([sys.executable, "-B", "-c", f"import sys; sys.path.insert(0, {str(root / 'chain')!r}); import config; config.configure_standalone(); config.load_flow()"],
                    env={**env, "PR_CHAIN_CONFIG": bad}, capture_output=True, text=True)
bad_ok = r2.returncode != 0 and "not a flow.json limit" in r2.stderr
print("unknown limit is an error: " + ("ok" if bad_ok else "FAIL " + r2.stderr[-300:]))
r3 = subprocess.run([sys.executable, "-B", "-c", f"import os, sys; sys.path.insert(0, {str(root / 'chain')!r}); import config; "
                     "config.configure_standalone(); config.kit_env_defaults(); print(os.environ['KIT_TRAIN'])"], env={**env, "PR_CHAIN_CONFIG": fixture_config.path(), "PR_CHAIN_WT_ROOT": str(d / "root" / "wt")}, capture_output=True, text=True)
train_ok = r3.stdout.strip() == str(d / "root" / "pr-chain-train")
print("fold worktree beside the stage worktrees: " + ("ok" if train_ok else "FAIL " + (r3.stdout + r3.stderr)[-300:]))
sys.exit(0 if r.returncode == 0 and bad_ok and train_ok else 1)
