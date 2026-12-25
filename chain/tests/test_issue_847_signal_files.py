"""#847: a file that tells another process "go on" is complete from the moment it has its name."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_shared_resume_integration as takeover  # noqa: E402


class SignalFiles(unittest.TestCase):
    def test_a_signal_file_gets_its_name_only_when_it_is_complete(self):
        value, seen, replace = {"pid": 7, "node": "checkpoint"}, [], os.replace
        with tempfile.TemporaryDirectory(prefix="signal-file-") as folder:
            path = Path(folder) / "new" / "controller-a-ready.json"

            def look(source, target):
                seen.append((path.exists(), json.loads(Path(source).read_text())))
                replace(source, target)

            with patch("os.replace", look):
                takeover.write_json(path, value)
            self.assertEqual(seen, [(False, value)])
            self.assertEqual(takeover.read_json(path), value)
            self.assertEqual([entry.name for entry in path.parent.iterdir()], [path.name])


if __name__ == "__main__":
    unittest.main()
