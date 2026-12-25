"""#731, step 2: a run keeps one status comment on its pull request and edits it, and asks GitHub only for what can have
changed. A real claim store on this computer; GitHub is a function in this file."""
import importlib
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
HOME = pathlib.Path(tempfile.mkdtemp(prefix="gh731-status-home-"))
os.environ.update(HOME=str(HOME), PR_CHAIN_STATE_DIR=str(HOME / "state"))
github = importlib.import_module("github")
shared_authority = importlib.import_module("shared_authority")
shared_visibility = importlib.import_module("shared_visibility")


class _Fixed(dict):
    """An edit history that shows the same texts for every comment."""

    def __init__(self, texts):
        super().__init__()
        self.texts = texts

    def get(self, *_args):
        return self.texts


class StatusComments(unittest.TestCase):
    """GitHub limits new comments more than anything else, so a run keeps one status comment and edits it."""

    def setUp(self):
        root = pathlib.Path(tempfile.mkdtemp(prefix="gh731-status-", dir=HOME))
        subprocess.run(["git", "init", "-q", "--bare", str(root / "remote.git")], check=True)
        subprocess.run(["git", "clone", "-q", str(root / "remote.git"), str(root / "checkout")], check=True, capture_output=True)
        self.visibility = shared_visibility
        self.authority = shared_authority.SharedAuthority(shared_authority.GitPushRefStore(root / "checkout"), verify_delay_seconds=0)
        self.pr = shared_authority.ResourceIdentity("o/r", shared_authority.ResourceKind.PR, 7)
        self.claim = self.authority.acquire(self.pr, "machine-a", "run-a")
        self.comments, self.labels, self.sent, self.lose_reply, self.not_sent = [], {"bug"}, [], False, False
        self.edits, self.meanwhile = {}, []  # the texts of a comment, newest first; what a person writes right before the next edits
        self.after, self.late = None, 0  # what a person writes right after the next edit; answers without an edit history
        self.refuse_notes = False

    def request(self, method, path, body=None, **_kw):
        """GitHub: the comments and labels of pull request 7."""
        path = path.removeprefix("repos/o/r/")
        if self.not_sent and method != "GET":
            raise github.NotCarriedOut("the call was not sent")
        self.sent.append(f"{'READ' if path == 'graphql' else method} {path}")
        if path == "user":
            return {"login": "chainbot"}
        if path == "graphql":
            self.late, hidden = max(0, self.late - 1), self.late
            nodes = [] if hidden else [{"diff": text} for text in self.edits.get(body["variables"]["id"], [])]
            return {"data": {"node": {"userContentEdits": {"nodes": nodes}}}}
        if path == "issues/7/comments":
            if self.refuse_notes and method == "POST":
                raise github.GitHubError("refused")
            if method == "POST":
                self.comments.append({"id": len(self.sent), "node_id": f"IC_{len(self.sent)}", "user": {"login": "chainbot"}, "body": body["body"]})
            return self.comments[-1] if method == "POST" else self.comments
        if method == "PATCH":
            row = next((c for c in self.comments if path == f"issues/comments/{c['id']}"), None)
            if row is None:
                raise github.NotFound("gone", 404)
            if self.meanwhile:
                row["body"] = self.meanwhile.pop(0)(row["body"])
            self.edits[row["node_id"]] = [body["body"], row["body"]]
            row["body"] = body["body"]
            if self.after:
                row["body"], self.after = self.after(row["body"]), None
                self.edits[row["node_id"]].insert(0, row["body"])
                return {**row, "body": body["body"]}
            if self.lose_reply:
                raise ConnectionError("the reply was lost")
            return row
        if method == "DELETE":
            self.labels.discard(path.rsplit("/", 1)[1].replace("%2F", "/"))
        elif method == "POST":
            self.labels |= set(body["labels"])
        elif path.startswith("labels/"):
            return {"name": path.removeprefix("labels/").replace("%2F", "/")}
        return [{"name": name} for name in sorted(self.labels)]

    def event(self, event_id, message, stage=None):
        config = {"stage_labels": {"claim": "chain/claim", "review": "chain/review", "needs_person": "chain/needs-person"}}
        self.visibility.Visibility(self.authority, self.claim, config, request=self.request).event(event_id, stage=stage, message=message)

    def count(self, start):
        return sum(1 for row in self.sent if row.startswith(start))

    def test_a_run_posts_one_status_comment_and_edits_it(self):
        messages = ["verified shared ownership for pr #7", "starting review at abc123", "worker heartbeat 1 on pr #7",
                    "shared run ended with READY: done"]
        for n, message in enumerate(messages):
            self.event(f"event-{n}", message)
        self.event("event-3", messages[3])  # the same event again changes nothing
        self.assertEqual((len(self.comments), self.count("POST"), self.count("PATCH")), (1, 1, 4))  # the first edit is the proof
        body = self.comments[0]["body"]
        self.assertEqual(sorted(messages, key=body.index), messages)
        self.assertEqual(body.count("<!-- pr-chain-event:"), 4)
        self.assertRegex(body, r"\d{4}-\d\d-\d\d \d\d:\d\d UTC")  # an edit shows no time of its own
        self.assertTrue(self.visibility.wrote(body))
        self.assertFalse(self.visibility.wrote(body + "\n\nPlease look at this"))
        self.assertFalse(self.visibility.wrote("Please look at this:\n\n" + body))

    def test_a_restarted_process_edits_the_same_run_status_comment(self):
        self.event("event-1", "starting review at abc123")
        self.visibility._STATUS.clear()
        self.visibility._SHOWN.clear()
        self.event("event-2", "worker heartbeat 1 on pr #7")
        self.assertEqual((len(self.comments), self.count("POST"), self.count("PATCH")), (1, 1, 2))

    def test_a_status_update_does_not_replace_a_persons_edit(self):
        note = "Please pause this run until I review it."
        self.event("event-1", "starting review at abc123")
        self.comments[0]["body"] += "\n\n" + note
        self.event("event-2", "worker heartbeat 1 on pr #7")
        bodies = [row["body"] for row in self.comments]
        self.assertIn(note, bodies[0])
        self.assertTrue(any("worker heartbeat 1" in body for body in bodies))

    def test_a_persons_edit_between_the_look_and_the_write_is_put_back(self):
        """GitHub has no edit that fails when the comment changed, so the edit history shows what the write replaced."""
        self.event("event-1", "starting review at abc123")
        self.meanwhile = [lambda text: text + "\n\nPlease pause this run."]
        self.event("event-2", "worker heartbeat 1 on pr #7")
        self.assertIn("Please pause this run.", self.comments[0]["body"])
        self.assertIn("starting review", self.comments[0]["body"])
        self.assertEqual([("heartbeat 1" in row["body"]) for row in self.comments], [False, True])
        self.event("event-3", "worker heartbeat 2 on pr #7")  # the run goes on in its own comment
        self.assertEqual([("heartbeat 2" in row["body"]) for row in self.comments], [False, True])

    def test_a_person_who_edits_again_while_the_text_is_put_back_keeps_the_newest_text(self):
        self.event("event-1", "starting review at abc123")
        self.meanwhile = [lambda text: "First thought.", lambda text: "Second thought."]
        self.event("event-2", "worker heartbeat 1 on pr #7")
        self.assertEqual(self.comments[0]["body"], "Second thought.")
        self.assertIn("heartbeat 1", self.comments[1]["body"])

    def notes(self):
        return [row["body"] for row in self.comments if "edit history" in row["body"]]

    def test_an_edit_history_that_github_does_not_show_is_said_openly(self):
        """The history was there and then is not: a person's text may be hidden. A person hears of it once, and no comment is edited again."""
        for number, shown in enumerate(([], ["cut short", "other"], [None])):
            with self.subTest(shown=shown):
                self.comments.clear()
                self.visibility._STATUS.clear()
                self.visibility._SHOWN.clear()
                self.event(f"event-{number}-1", "starting review at abc123")
                self.meanwhile = [lambda text: text + "\n\nPlease pause this run."]
                with patch.object(self, "edits", _Fixed(shown)):
                    self.event(f"event-{number}-2", "worker heartbeat 1 on pr #7")
                    self.event(f"event-{number}-3", "worker heartbeat 2 on pr #7")
                self.assertEqual((len(self.comments), len(self.notes())), (3, 1))
                self.assertIn(f"#issuecomment-{self.comments[0]['id']}", self.notes()[0])
                self.assertIn("<!-- agent-note -->", self.notes()[0])  # never read as a person's feedback
                self.assertIn("heartbeat 1", self.comments[0]["body"])
                self.assertIn("heartbeat 2", self.comments[2]["body"])

    def test_nothing_is_edited_where_github_never_shows_an_edit_history(self):
        """An edit there could remove a person's text for good, so every event is a comment of its own."""
        with patch.object(self, "edits", _Fixed([])):
            self.event("event-1", "starting review at abc123")
            edits = self.count("PATCH")
            self.meanwhile = [lambda text: text + "\n\nPlease pause this run."]
            self.event("event-2", "worker heartbeat 1 on pr #7")
            self.visibility._STATUS.clear()
            self.visibility._SHOWN.clear()  # a new process
            self.event("event-3", "worker heartbeat 2 on pr #7", stage="review")
        self.assertEqual((edits, len(self.comments), self.notes()), (1, 3, []))
        self.assertIn("starting review", self.comments[0]["body"])
        self.assertNotIn("heartbeat", self.comments[0]["body"])

    def test_a_note_that_github_refuses_is_posted_after_the_next_update(self):
        self.event("event-1", "starting review at abc123")
        with patch.object(self, "edits", _Fixed([])):
            self.refuse_notes = True
            self.event("event-2", "worker heartbeat 1 on pr #7")
            self.refuse_notes = False
            self.event("event-3", "worker heartbeat 2 on pr #7")
        self.assertEqual((len(self.comments), len(self.notes())), (3, 1))
        self.assertEqual([sum(f"heartbeat {n}" in row["body"] for row in self.comments) for n in (1, 2)], [1, 1])

    def test_an_edit_history_that_shows_up_late_is_read_again(self):
        self.event("event-1", "starting review at abc123")
        self.meanwhile, self.late = [lambda text: text + "\n\nPlease pause this run."], 1
        self.event("event-2", "worker heartbeat 1 on pr #7")
        self.assertIn("Please pause this run.", self.comments[0]["body"])
        self.assertEqual(self.notes(), [])

    def test_a_persons_edit_right_after_the_write_is_left_alone(self):
        self.event("event-1", "starting review at abc123")
        self.after = lambda text: text + "\n\nThanks."
        self.event("event-2", "worker heartbeat 1 on pr #7")
        self.assertTrue(self.comments[0]["body"].endswith("Thanks."))
        self.assertEqual(self.notes(), [])

    def test_what_a_person_has_to_see_is_a_comment_of_its_own(self):
        """An edit notifies nobody."""
        self.event("event-1", "starting review at abc123", stage="review")
        self.event("event-2", "shared run ended with STUCK: no way forward", stage="needs_person")
        self.event("event-3", "shared run ended with AWAIT-HUMAN: screenshots posted", stage="human_gate")
        self.event("event-4", "Screenshot approval for head abc: UNCERTAIN.")
        self.assertEqual((len(self.comments), self.count("PATCH")), (4, 1))

    def test_an_edit_whose_reply_was_lost_is_neither_repeated_nor_written_over(self):
        self.event("event-1", "starting review at abc123")
        self.lose_reply = True
        self.event("event-2", "worker heartbeat 1 on pr #7")  # it is found on GitHub, so it counts as done
        self.lose_reply = False
        self.event("event-3", "worker heartbeat 2 on pr #7")
        text = "".join(c["body"] for c in self.comments)
        for part in ("starting review", "heartbeat 1", "heartbeat 2"):
            self.assertEqual(text.count(part), 1, part)
        self.assertEqual(len(self.comments), 1)

    def test_a_status_comment_that_was_deleted_or_is_full_is_followed_by_a_new_one(self):
        self.event("event-1", "starting review at abc123")
        self.comments.clear()
        self.event("event-2", "worker heartbeat 1 on pr #7")
        self.assertEqual(len(self.comments), 1)
        with patch.object(self.visibility, "COMMENT_ROOM", 100):
            self.event("event-3", "worker heartbeat 2 on pr #7")
        self.assertEqual(len(self.comments), 2)

    def test_a_comment_that_was_not_sent_leaves_nothing_pending(self):
        """The gateway could not keep its records, so it sent nothing: nobody has to look for that comment on GitHub."""
        self.event("event-1", "starting review at abc123")
        self.not_sent = True
        with self.assertRaises(github.NotCarriedOut):
            self.event("event-2", "worker heartbeat 1 on pr #7")
        self.not_sent = False
        self.assertIsNone(self.authority.read(self.pr).record.pending_effect)
        self.event("event-3", "worker heartbeat 2 on pr #7")
        self.assertIn("heartbeat 2", self.comments[-1]["body"])

    def test_another_run_has_a_comment_of_its_own(self):
        self.event("event-1", "starting review at abc123")
        released = self.authority.release(self.pr, self.claim.record.generation, "run-a")
        self.claim = self.authority.acquire(self.pr, "machine-a", "run-b", expected_oid=released.oid, allow_released=True)
        self.event("event-1", "starting review at abc123")
        self.assertEqual((len(self.comments), self.count("PATCH")), (2, 1))  # the proof holds for both

    def test_a_state_change_asks_only_for_what_can_have_changed(self):
        self.event("event-1", "verified shared ownership for pr #7", stage="claim")
        self.event("event-2", "starting review at abc123", stage="review")
        self.event("event-3", "starting claim at abc123", stage="claim")
        self.sent.clear()
        self.event("event-4", "starting review at abc456", stage="review")
        self.assertEqual([row.split("/", 1)[0] for row in self.sent],
                         ["GET issues", "POST issues", "DELETE issues", "GET issues", "PATCH issues", "READ graphql"])
        self.assertTrue(self.sent[-3].endswith("issues/7/comments"), self.sent)
        self.assertEqual(self.labels, {"bug", "chain/review"})


if __name__ == "__main__":
    unittest.main()
