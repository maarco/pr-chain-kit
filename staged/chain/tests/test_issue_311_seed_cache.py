"""Prompt seeding recovers from invalid cache contents."""
import json
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import config


def main():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        base = root / "base"
        base.mkdir()
        (base / "fix.md").write_text("kit", encoding="utf-8")
        (base / "é.md").write_text("unicode", encoding="utf-8")
        with patch.object(config, "PROMPTS_BASE", base):
            for index, value in enumerate((1, None, True, "fix.md", {"fix.md": 1}, [[1]], [1], [None])):
                dest = root / str(index)
                dest.mkdir()
                (dest / config.SEEDED).write_text(json.dumps(value), encoding="utf-8")
                (dest / "fix.md").write_text("edited", encoding="utf-8")
                config.seed_prompts(dest)
                assert (dest / "fix.md").read_text(encoding="utf-8") == "edited"
                assert (dest / "é.md").read_text(encoding="utf-8") == "unicode"
                assert json.loads((dest / config.SEEDED).read_text()) == ["fix.md", "é.md"]
                (dest / "é.md").unlink()
                config.seed_prompts(dest)
                assert not (dest / "é.md").exists(), "a deleted seeded prompt must stay deleted"
            dest = root / "missing"
            config.seed_prompts(dest)
            assert (dest / "fix.md").exists()
            dest = root / "malformed"
            dest.mkdir()
            (dest / config.SEEDED).write_text("{", encoding="utf-8")
            config.seed_prompts(dest)
            assert (dest / "fix.md").exists()
    print("prompt seed cache recovery: ok")


if __name__ == "__main__":
    main()
