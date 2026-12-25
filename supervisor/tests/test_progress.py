"""The progress note in the request, including the limits of app signals."""
from unittest import mock

from supervisor import artifacts, core, doc_comments, docs, page_seen, progress, questions, web_chat, web_seen
from supervisor.tests.test_app_api import AppTest, CID, turn


class ProgressTest(AppTest):
    def setUp(self):
        super().setUp()
        self.name = "wisp"
        self.root = self.inst / self.name / "notes"
        self.plan = self.root / "docs/plan.md"
        self.plan.write_text("Alpha\nBeta\nGamma\n")
        self.board = self.root / "artifacts/board/index.html"
        self.board.parent.mkdir(parents=True)
        self.board.write_text("<title>Board</title>")
        self.chat_record = self.chat([
            turn("user", "2026-11-03T14:00:00", "Make a plan"),
            turn("assistant", "2026-11-03T14:01:00", "Plan ready", docs=[{"path": "plan.md"}],
                 artifacts=[{"slug": "board"}]),
            turn("assistant", "2026-11-03T14:01:00", "Second answer"),
            turn("user", "2026-11-03T14:02:00", "Continue", via="voice"),
        ])

    def request(self):
        return web_chat._api_messages(self.chat_record)

    def note(self):
        return next((m["content"] for m in self.request() if m["role"] == "system"
                     and m["content"].startswith(web_chat.THREADS_DIGEST)), "")

    def test_baseline_and_absent_marks_are_unknown_then_open_and_save(self):
        with mock.patch.object(docs, "snapshot", side_effect=AssertionError("no inventory on reply")):
            self.assertEqual(self.note(), "")
        page_seen.baseline(self.name)                 # its inventory opens nothing
        self.assertEqual(self.note(), "")
        self.assertTrue(page_seen.mark(self.name, "docs", "plan.md", docs.digest(self.name, "plan.md")))
        page_seen.operator_saved(self.name, "artifacts", "board", artifacts.summary(self.name, "board")["version"])
        self.assertIn('docs "plan.md": opened at its current version.', self.note())
        self.assertIn('artifacts "board": opened at its current version.', self.note())
        self.assertNotIn("explicitly accepted", self.note())
        self.plan.write_text("Another version")
        self.assertIn('docs "plan.md": changed since it was last opened.', self.note())
        page_seen.forget(self.name, "docs", "plan.md")
        self.assertNotIn("plan.md", self.note())

    def test_save_is_an_opening_even_when_the_instance_has_changed_it_again(self):
        page_seen.baseline(self.name)
        saved = docs.digest(self.name, "plan.md")
        self.plan.write_text("New version")
        page_seen.operator_saved(self.name, "docs", "plan.md", saved)
        self.assertIn('docs "plan.md": changed since it was last opened.', self.note())
        page_seen.mark(self.name, "docs", "plan.md", docs.digest(self.name, "plan.md"))
        page_seen.operator_saved(self.name, "docs", "plan.md", saved)
        self.assertIn('docs "plan.md": opened at its current version.', self.note())

    def test_all_signals_in_digest_and_warm_request(self):
        self.chat_record["turns"].insert(3, turn("assistant", "2026-11-03T14:01:00", "Third answer"))
        web_chat.save(self.chat_record)
        web_seen._advance(self.name, CID, {"last": "2026-11-03T14:01:00", "last_count": 1})
        page_seen.mark(self.name, "docs", "plan.md", docs.digest(self.name, "plan.md"))
        page_seen.mark(self.name, "artifacts", "board", artifacts.summary(self.name, "board")["version"])
        self.board.write_text("<title>New Board</title>")
        choices = {"options": [{"label": "First"}, {"label": "Second"}], "multiple": False}
        for file, text, read in (("answered.md", "Choose a plan", True), ("waiting.md", "Choose a date", False),
                                 ("unknown.md", "Closed without a choice", True)):
            self.message("2026-11-03T14:01:30", file, text, read=read, kind="question", choices=choices, thread=CID)
        questions.save_answers({"answered.md": {"answer": {"picked": [1], "other": "Friday"}}})
        for i, old in enumerate(("Alpha", "Beta", "Gamma"), 1):
            doc_comments.parse_answer(self.name, f'### comment on notes/docs/plan.md: "{old}"\n'
                                      f'```suggestion\n<<<<<<<\n{old}\n=======\nNew {old}\n>>>>>>>\n```',
                                      [], chat_turn_ref=f"{CID}#{i}")
        for thread, decision in (("c1", "accepted"), ("c2", "rejected")):
            post = next(t for t in doc_comments.threads(self.name) if t["id"] == thread)["posts"][0]
            doc_comments.decide(self.name, "plan.md", [{"pid": post["pid"], "n": 0}], decision)
        expected = '''Other open threads:
- none

Progress signals from the operator's SHAFT apps only. Shown does not mean read. Opened does not mean read or approved. Anything not listed is unknown.
- Answer at 2026-11-03T14:01:00 (turn 2): no device has shown it yet.
- Answer at 2026-11-03T14:01:00 (turn 3): no device has shown it yet.
- docs "plan.md": opened at its current version.
- artifacts "board": changed since it was last opened.
- Question "Choose a plan": explicitly answered: "Second", "Friday".
- Question "Choose a date": waiting for an answer.
- Suggested edit c3 #0 on "plan.md": waiting for a decision.
- Suggested edit c1 #0 on "plan.md": explicitly accepted.
- Suggested edit c2 #0 on "plan.md": explicitly rejected.'''
        self.assertEqual(self.note(), expected)
        with mock.patch.object(web_chat, "_post", return_value=(200, {})) as post:
            web_chat.warm_voice(self.chat_record)
        self.assertIn({"role": "system", "content": expected}, post.call_args.args[2]["messages"])
        (self.inst / self.name / "config.env").write_text("READING_PROGRESS=off\n")
        self.assertEqual(self.note(), "")

    def test_suggestions_from_cleared_and_retried_turns_do_not_reappear(self):
        self.chat_record["turns"][2]["retried"] = True
        self.chat_record["turns"].append(turn("assistant", "2026-11-03T14:03:00", "Updated plan",
                                              docs=[{"path": "plan.md"}]))
        self.chat_record["clears"] = [{"at": "2026-11-03T14:01:00", "turn": 2}]
        for i, old in zip((1, 2, 4), ("Alpha", "Beta", "Gamma")):
            doc_comments.parse_answer(self.name, f'### comment on notes/docs/plan.md: "{old}"\n'
                                      f'```suggestion\n<<<<<<<\n{old}\n=======\nNew {old}\n>>>>>>>\n```',
                                      [], chat_turn_ref=f"{CID}#{i}")
        self.assertNotIn("Suggested edit c1", self.note())
        self.assertNotIn("Suggested edit c2", self.note())
        self.assertIn("Suggested edit c3", self.note())

    def test_empty_stops_do_not_shift_the_same_second_progress_count(self):
        """Empty stops made progress report already shown and nonexistent answers."""
        stamp = "2026-11-03T14:01:00"
        stopped = turn("assistant", stamp, note="stopped by you", note_kind="stopped")
        self.chat_record = self.chat([
            turn("user", "2026-11-03T14:00:00", "Aloud", via="voice"), stopped,
            turn("user", stamp, "Typed"), turn("assistant", stamp, "Shown"),
            stopped, turn("assistant", stamp, "New"),
        ])
        web_seen._advance(self.name, CID, {"last": stamp, "last_count": 1})
        answers = [line for line in self.note().splitlines() if line.startswith("- Answer at ")]
        self.assertEqual(answers, [f"- Answer at {stamp} (turn 5): no device has shown it yet."])

    def test_an_answer_heard_aloud_is_not_told_as_never_shown(self):
        """In the car no screen draws the answer: it was heard all the same."""
        self.chat_record = self.chat([
            turn("user", "2026-11-03T14:00:00", "Aloud", via="voice"),
            turn("assistant", "2026-11-03T14:01:00", "Said aloud"),
            turn("user", "2026-11-03T14:02:00", "Typed"),
            turn("assistant", "2026-11-03T14:03:00", "Written"),
            turn("user", "2026-11-03T14:04:00", "Go on"),
        ])
        web_seen._advance(self.name, CID, {"last": "2026-11-03T13:00:00", "last_count": 1})
        self.assertNotIn("(turn 1)", self.note())
        self.assertIn("(turn 3): no device has shown it yet.", self.note())

    def test_newest_eight_distinct_pages_and_other_threads_share_one_note(self):
        self.chat_record = self.chat([
            turn("assistant", "2026-11-03T14:00:00", "Old", docs=[{"path": "old.md"}]),
            turn("assistant", "2026-11-03T14:01:00", "New", docs=[{"path": f"{i}.md"} for i in range(7)],
                 artifacts=[{"slug": "board"}]),
            turn("assistant", "2026-11-03T14:02:00", "Updated", docs=[{"path": "0.md"}]),
            turn("user", "2026-11-03T14:03:00", "Continue"),
        ])
        self.chat([turn("user", "2026-11-03T14:00:00", "Other thread")], cid="web-other")
        for i in range(7):
            (self.root / f"docs/{i}.md").write_text(f"{i}")
            page_seen.mark(self.name, "docs", f"{i}.md", docs.digest(self.name, f"{i}.md"))
        page_seen.mark(self.name, "artifacts", "board", artifacts.summary(self.name, "board")["version"])
        digest = self.note()
        self.assertIn("web-other", digest)
        self.assertIn("read_thread reads any of them.\n\n" + progress.HEADER, digest)
        self.assertEqual(digest.count("opened at its current version."), 8)
        self.assertEqual(digest.count('docs "0.md"'), 1)
        self.assertNotIn("old.md", digest)
        (self.inst / self.name / "config.env").write_text("READING_PROGRESS=off\n")
        self.assertIn("web-other", self.note())
        self.assertNotIn(progress.HEADER, self.note())

    def test_failure_goes_on_and_empty_conversation_has_no_note(self):
        with mock.patch.object(page_seen, "openings", side_effect=OSError("broken")), mock.patch.object(core, "log") as log:
            self.assertEqual(self.note(), "")
            log.assert_called_once()
        self.chat_record = self.chat([turn("user", "2026-11-03T14:00:00", "Hello")])
        self.assertEqual(self.request(), [{"role": "user", "content": "Hello"}])
