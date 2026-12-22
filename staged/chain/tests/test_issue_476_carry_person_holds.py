"""Converting a pr-chain.toml install keeps the pull requests a person has parked (#476)."""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TOML = '''[repo]
slug = "fixture/example"
checkout = "{checkout}"

[accounts]
authors = ["author", "merger"]
trusted = ["author"]
merger = "merger"
approver_of = {{ "merger" = "author" }}
checks = ["ci/tests"]

[paths]
work = "{work}"
'''
SAVED = {1: {"status": "NEEDS-PERSON", "why": "a person has to decide"}, 2: {"status": "STUCK"}, 3: {"status": "POLICY-HOLD"},
         4: {"status": "RESTING", "operator_stopped": True}, 5: {"status": "WAITING-CI"}, 6: {"status": "MERGED"},
         7: {"status": "AWAIT-HUMAN"}}
HELD = {1, 2, 3, 4}


def main():
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp).resolve()
        work = home / "old" / "work"
        for number, state in SAVED.items():
            (work / "prs" / str(number)).mkdir(parents=True)
            (work / "prs" / str(number) / "STATE.json").write_text(json.dumps(state))
            (work / "prs" / str(number) / "r1-review").mkdir()  # run folders stay behind: only the hold moves
        (work / "prs" / "8").mkdir()
        (work / "prs" / "8" / "STATE.json").write_text("not json")
        old = home / "old" / "pr-chain.toml"
        old.write_text(TOML.format(checkout=home / "checkout", work=work))
        env = {**os.environ, "HOME": str(home), "PR_CHAIN_CONFIG": ""}
        result = subprocess.run([sys.executable, "-B", str(ROOT / "pr_chain_kit/cli.py"), "migrate-config", str(old), str(home / "new")],
                                env=env, capture_output=True, text=True, check=False, timeout=120)
        assert result.returncode == 0, (result.stdout, result.stderr)
        settings = json.loads((home / "new" / "settings.json").read_text())
        new_work = Path(settings["paths"]["work"])
        assert new_work != work and new_work.is_dir()
        carried = {int(folder.name): sorted(item.name for item in folder.iterdir()) for folder in (new_work / "prs").iterdir()}
        assert carried == {number: ["STATE.json"] for number in HELD}, carried
        for number in HELD:
            assert json.loads((new_work / "prs" / str(number) / "STATE.json").read_text()) == SAVED[number]
        assert sorted(item.name for item in (work / "prs").iterdir()) == [str(n) for n in range(1, 9)]  # the old folder is untouched
    print("person-held pull requests stay parked across the conversion: ok")


if __name__ == "__main__":
    main()
