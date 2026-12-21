"""The setup plugin loads, and its skill only names commands and options that exist (#608)."""
import json
import pathlib
import re
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]


def main():
    market = json.loads((ROOT / ".claude-plugin/marketplace.json").read_text())
    assert market["name"] == "pr-chain-kit", market
    [entry] = market["plugins"]
    plugin = ROOT / entry["source"]
    manifest = json.loads((plugin / ".claude-plugin/plugin.json").read_text())
    assert entry["name"] == manifest["name"] == "pr-chain", (entry, manifest)

    skill = (plugin / "skills/setup/SKILL.md").read_text()
    head = skill.split("---")[1]
    assert re.search(r"(?m)^name: setup$", head) and re.search(r"(?m)^description: \S", head), head

    code = "\n".join(re.findall(r"```bash\n(.*?)```", skill, re.S))
    cli = (ROOT / "bin/pr-chain").read_text() + (ROOT / "pr_chain_kit/cli.py").read_text()
    for sub in re.findall(r"(?m)^pr-chain ([a-z-]+)", code):
        assert re.search(rf'add_parser\("{sub}"|"{sub}"|(?m:^  {sub}\b)', cli), f"pr-chain {sub} does not exist"
    helped = subprocess.run([sys.executable, "-B", "-m", "pr_chain_kit.cli", "init", "--help"], cwd=ROOT,
                            capture_output=True, text=True, check=True).stdout
    for line in re.findall(r"(?m)^pr-chain init(.*)$", code):
        for flag in re.findall(r"--[a-z-]+", line):
            assert flag in helped, f"pr-chain init has no {flag}"
    assert not re.search(r"(?m)^(nohup )?pr-chain loop|^pr-chain run \S+ --land", "\n".join(re.findall(r"```bash\n(.*?)```", skill.split("## Go live")[0], re.S))), "go-live in setup"
    for rule in ("Do not run `--land` or `pr-chain loop` until the user says so", "Never ask for a password or token", "NO-BUILD"):
        assert rule in skill, f"the skill lost a safety rule: {rule}"
    assert "/plugin install pr-chain --marketplace maarco/pr-chain-kit" in (ROOT / "README.md").read_text()
    print("setup plugin: manifests load, commands and options exist, safety rules present: ok")


if __name__ == "__main__":
    main()
