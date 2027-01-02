"""#1052: a saved state adds only its change to Git's history, not the whole project twice."""
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import shared_checkpoint
from shared_checkpoint import CheckpointIntegrityError, capture_checkpoint, restore_checkpoint

RUN = {"repository": "example/project", "resource": {"repository": "example/project", "kind": "pr", "number": 7},
       "generation": "generation-1", "run_id": "run-1"}
WHO = ("-c", "user.name=test", "-c", "user.email=test@example.invalid")


def git(path, *args, data=None):
    return subprocess.run(["git", "-C", str(path), *WHO, *args], check=True, capture_output=True, text=True, input=data).stdout.strip()


class SmallSaves(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.repo = self.root / "repo"
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.repo)], check=True)
        self.write(".github/workflows/ci.yml", "on: push\n")
        self.write("large.txt", "".join(f"line {n} of a file that nobody changes\n" for n in range(20_000)))
        for name in ("staged.txt", "both.txt", "working.txt", "removed.txt"):
            self.write(name, f"{name}\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "base")
        self.base = git(self.repo, "rev-parse", "HEAD")

    def write(self, name, text):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def change(self):
        """One change of each kind: staged, staged and changed again, only in the folder, deleted, new."""
        self.write("staged.txt", "in the index\n")
        self.write("both.txt", "first\n")
        git(self.repo, "add", "staged.txt", "both.txt")
        self.write("both.txt", "second\n")
        self.write("working.txt", "only in the folder\n")
        git(self.repo, "rm", "-q", "removed.txt")
        self.write("new.txt", "not known to Git\n")

    def save(self):
        return capture_checkpoint(self.repo, stage="fix", config_version="1", allow_untracked=["new.txt"], **RUN)

    def restore(self, oid):
        """The file states and the contents of a restored save."""
        folder = self.root / f"restored-{oid[:8]}"
        result = restore_checkpoint(self.repo, oid, folder, **RUN)
        self.assertEqual(result.base_oid, self.base)
        files = {p.name: p.read_text(encoding="utf-8") for p in folder.iterdir() if p.is_file() and p.name not in (".git", "large.txt")}
        return git(folder, "status", "--porcelain"), files

    def old_save(self, snapshot, **changes):
        """The same work as a save of an earlier release: one commit with two folders."""
        manifest = {**snapshot.manifest, "schema_version": 1, **changes}
        manifest.pop("digest")
        manifest["digest"] = hashlib.sha256(shared_checkpoint._canonical_json(manifest)).hexdigest()
        blob = git(self.repo, "hash-object", "-w", "--stdin", data=json.dumps(manifest))
        tree = git(self.repo, "mktree", data=(f"040000 tree {snapshot.working_tree_oid}\tworking\n"
                                              f"040000 tree {snapshot.staged_tree_oid}\tstaged\n100644 blob {blob}\tmanifest.json\n"))
        return git(self.repo, "commit-tree", tree, "-p", self.base, "-m", "old save")

    def history(self, oid):
        """What a scan of the whole history reads for this save: the text of every commit that main does not have."""
        return git(self.repo, "log", "-p", "-U0", "--full-history", oid, f"^{self.base}")

    def test_a_save_adds_only_its_change_to_the_history(self):
        self.change()
        text = self.history(self.save().commit_oid)
        self.assertLess(len(text), 8_000)
        self.assertNotIn("nobody changes", text)

    def test_every_changed_line_and_the_notes_are_still_there_to_be_scanned(self):
        self.change()
        text = self.history(self.save().commit_oid)
        for line in ("+in the index", "+first", "+second", "+only in the folder", "+not known to Git", '"run_id":"run-1"'):
            self.assertIn(line, text.replace('": "', '":"'))

    def test_a_push_of_a_save_starts_no_workflow(self):
        self.change()
        names = git(self.repo, "ls-tree", "-r", "--name-only", self.save().commit_oid).splitlines()
        self.assertEqual([name for name in names if name.startswith(".github/")], [])

    def test_a_save_comes_back_exactly(self):
        self.change()
        status, files = self.restore(self.save().commit_oid)
        self.assertEqual(status.splitlines(), ["MM both.txt", "D  removed.txt", "M  staged.txt", " M working.txt", "?? new.txt"])
        self.assertEqual(files, {"staged.txt": "in the index\n", "both.txt": "second\n", "working.txt": "only in the folder\n",
                                 "new.txt": "not known to Git\n"})

    def test_a_save_without_any_change_comes_back(self):
        self.assertEqual(self.restore(self.save().commit_oid)[0], "")

    def test_a_save_of_an_earlier_release_still_comes_back(self):
        self.change()
        snapshot = self.save()
        self.assertEqual(self.restore(self.old_save(snapshot)), self.restore(snapshot.commit_oid))

    def test_a_save_that_does_not_fit_its_notes_is_refused(self):
        self.change()
        snapshot = self.save()
        parts = git(self.repo, "rev-list", "--parents", "-n", "1", snapshot.commit_oid).split()[1:]
        self.assertEqual(len(parts), 2, "a save joins its notes and its work")
        note, work = parts
        notes = git(self.repo, "rev-parse", f"{note}^{{tree}}")
        base_tree = git(self.repo, "rev-parse", f"{self.base}^{{tree}}")

        def commit(tree, *parents):
            return git(self.repo, "commit-tree", tree, *(arg for oid in parents for arg in ("-p", oid)), "-m", "save")

        staged = git(self.repo, "rev-parse", f"{work}^")
        wrong = {
            "other files": commit(notes, note, commit(base_tree, staged)),
            "other index": commit(notes, note, commit(snapshot.working_tree_oid, commit(base_tree, self.base))),
            "one step missing": commit(notes, note, commit(snapshot.working_tree_oid, self.base)),
            "other notes on top": commit(base_tree, note, work),
            "notes with a past": commit(notes, commit(notes, self.base), work),
            "a third part": commit(notes, note, work, self.base),
            "new number, old shape": self.old_save(snapshot, schema_version=2),
        }
        for name, oid in wrong.items():
            with self.subTest(name), self.assertRaises(CheckpointIntegrityError):
                restore_checkpoint(self.repo, oid, self.root / name.replace(" ", "-"), **RUN)


if __name__ == "__main__":
    unittest.main()
