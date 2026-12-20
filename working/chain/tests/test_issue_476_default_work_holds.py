"""A legacy install with no paths.work keeps person-held state from its default work folder (#476)."""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def main():
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp).resolve()
        old = home / "pr-chain.toml"
        old.write_text('[repo]\nslug = "fixture/example"\n')
        old_work = home / ".local/state/pr-chain/work"
        saved = old_work / "prs/42/STATE.json"
        saved.parent.mkdir(parents=True)
        state = {"status": "NEEDS-PERSON", "why": "needs maintainer"}
        saved.write_text(json.dumps(state))
        env = {key: value for key, value in os.environ.items()
               if not key.startswith(("KIT_", "PR_CHAIN_", "XDG_"))}
        env.update(HOME=tmp, PR_CHAIN_CONFIG=str(old), PYTHONDONTWRITEBYTECODE="1")
        script = f"import sys; sys.path.insert(0, {str(ROOT / 'chain')!r}); import config; config.configure_standalone()"
        result = subprocess.run([sys.executable, "-B", "-c", script], cwd=ROOT, env=env,
                                capture_output=True, text=True, check=False, timeout=30)
        assert result.returncode == 0, (result.stdout, result.stderr)
        settings = json.loads((home / "config/settings.json").read_text())
        new_work = Path(settings["paths"]["work"])
        copied = new_work / "prs/42/STATE.json"
        assert copied.is_file(), "person-held state from the default legacy work folder was not carried"
        assert json.loads(copied.read_text()) == state
        assert saved.is_file(), "conversion must leave the old work folder untouched"
    print("default legacy work folder person-held state survives conversion: ok")


if __name__ == "__main__":
    main()
