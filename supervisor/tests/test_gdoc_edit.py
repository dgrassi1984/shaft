"""Google Docs proposals, from the broker's text edits through the operator's answer."""
import io
import json
import random
import re
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlencode, urlsplit

from supervisor import battery, broker, core, gdoc_edit, google, messages, outbox, questions, web_alerts, web_chat
from supervisor.tests import test_app_api
from supervisor.tests.google_docs import ADDRESS, FILE, TITLE, FakeDocs, Tab, Table, segment

HANDLE = f"work/{FILE}"
SECRETS = {"GMAIL_WORK_CLIENT_ID": "fixture-client", "GMAIL_WORK_CLIENT_SECRET": "fixture-secret"}
GRANT = {"account": "work", "file": FILE, "name": TITLE}
ORIGINAL = "Opening paragraph.\nKeep this paragraph.\n"
EDITS = [{"old": "Opening", "new": "Updated"}]
CHANGES = [{"tab": "", "before": "Opening paragraph.", "after": "Updated paragraph."}]


def save_account(scope=google.DRIVE_FILE):
    google._save_account("work", {"address": ADDRESS, "client": "work", "refresh_token": "fixture-refresh",
                                  "scope": scope})


class GoogleCase(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.sup = Path(temp)
        self.enterContext(mock.patch.object(core, "SUP_DIR", self.sup))
        save_account()
        self.acct = google.Account("work", SECRETS)

    def serve(self, *tabs):
        fake = FakeDocs(*tabs)
        self.enterContext(mock.patch.object(google, "urlopen", fake))
        return fake


class PlannerTest(GoogleCase):
    def plan(self, fake, *edits):
        return gdoc_edit.plan(gdoc_edit.parse(fake.document()), gdoc_edit.check_edits(list(edits)))

    def execute(self, fake, *edits):
        changes, requests = self.plan(fake, *edits)
        self.acct.edit_google_doc(FILE, fake.revision_id, requests)
        return changes

    def test_replacement_insertion_removal_and_several_edits(self):
        body = segment("Red apples with stems.\nKeep the pears.\nDiscard this label.\n")
        fake = self.serve(Tab("main", "Main", [body]))
        changes = self.execute(fake, {"old": "Discard this label.", "new": ""},
                               {"old": "Red", "new": "Green"}, {"old": "pears", "new": "ripe pears"})
        self.assertEqual(body.text(), "Green apples with stems.\nKeep the ripe pears.\n\n")
        self.assertEqual(changes, [
            {"tab": "", "before": "Red apples with stems.", "after": "Green apples with stems."},
            {"tab": "", "before": "Keep the pears.", "after": "Keep the ripe pears."},
            {"tab": "", "before": "Discard this label.", "after": ""},
        ])

    def test_joined_paragraphs_and_inserted_paragraph_break(self):
        body = segment("first line\nsecond line\nthird line\n")
        fake = self.serve(Tab("main", "Main", [body]))
        changes = self.execute(fake, {"old": "line\nsecond", "new": "line and second"},
                               {"old": "third line", "new": "third\nline"})
        self.assertEqual(body.text(), "first line and second line\nthird\nline\n")
        self.assertEqual(changes, [
            {"tab": "", "before": "first line\nsecond line", "after": "first line and second line"},
            {"tab": "", "before": "third line", "after": "third\nline"},
        ])

    def test_table_cells_and_other_body_text_have_separate_positions(self):
        left, right, tail = segment("left cell\n"), segment("right cell\n"), segment("end body\n")
        fake = self.serve(Tab("main", "Main", [segment("start body\n"), Table([[left, right]]), tail]))
        with self.assertRaisesRegex(gdoc_edit.Refused, "no such passage"):
            self.plan(fake, {"old": "cell\nright", "new": "joined"})
        with self.assertRaisesRegex(gdoc_edit.Refused, "last line break"):
            self.plan(fake, {"old": "left cell\n", "new": "left cell"})
        self.execute(fake, {"old": "left", "new": "first"}, {"old": "right", "new": "second"},
                     {"old": "end body", "new": "finish"})
        self.assertEqual([left.text(), right.text(), tail.text()], ["first cell\n", "second cell\n", "finish\n"])

    def test_same_passage_in_two_tabs_requires_a_tab_title(self):
        one, two = segment("Same text\n"), segment("Same text\n")
        fake = self.serve(Tab("first", "First", [one]), Tab("second", "Second", [two]))
        with self.assertRaisesRegex(gdoc_edit.Refused, "there 2 times"):
            self.plan(fake, {"old": "Same", "new": "New"})
        changes = self.execute(fake, {"old": "Same", "new": "New", "tab": "Second"})
        self.assertEqual(changes, [{"tab": "Second", "before": "Same text", "after": "New text"}])
        self.assertEqual((one.text(), two.text()), ("Same text\n", "New text\n"))

    def test_emoji_before_and_inside_a_passage_uses_utf16_indices(self):
        body = segment("🌍 lead: red 🧪 vial.\n")
        fake = self.serve(Tab("main", "Main", [body]))
        original_emoji = body[12]
        self.execute(fake, {"old": "red 🧪 vial", "new": "blue 🧪 jar"})
        self.assertEqual(body.text(), "🌍 lead: blue 🧪 jar.\n")
        self.assertIn(original_emoji, body)
        self.assertEqual(original_emoji.char, "🧪")

    def test_soft_breaks_and_no_break_spaces_match_normalized_text(self):
        body = segment("red\xa0apple\x0bripens.\n")
        fake = self.serve(Tab("main", "Main", [body]))
        shown = gdoc_edit.render(gdoc_edit.parse(fake.document()), HANDLE)
        self.assertIn("red apple\nripens.", shown)
        changes = self.execute(fake, {"old": "red apple\r\nripens", "new": "green\xa0apple\nripens"})
        self.assertEqual(body.text(), "green\xa0apple\x0bripens.\n")
        self.assertEqual(changes, [{"tab": "", "before": "red apple\nripens.",
                                    "after": "green apple\nripens."}])

    def test_images_chips_and_suggested_runs_are_visible_but_cannot_be_edited(self):
        objects = [
            ({"inlineObjectElement": {"inlineObjectId": "image-1"}}, "[image]"),
            ({"person": {"personProperties": {"name": "Example Person"}}}, "[person: Example Person]"),
            ({"richLink": {"richLinkProperties": {"title": "Example Link"}}}, "[link: Example Link]"),
            ({"textRun": {"content": "pending", "suggestedInsertionIds": ["s1"]}}, "[suggested addition: pending]"),
            ({"textRun": {"content": "removed", "suggestedDeletionIds": ["s2"]}}, "[suggested deletion: removed]"),
        ]
        for element, marker in objects:
            with self.subTest(marker=marker):
                body = segment("before ", element, " after\n")
                fake = FakeDocs(Tab("main", "Main", [body]))
                shown = gdoc_edit.render(gdoc_edit.parse(fake.document()), HANDLE)
                self.assertIn(f"before {marker} after", shown)
                for old in (f"before {marker} after", "before  after", "before \ufffc after"):
                    with self.assertRaisesRegex(gdoc_edit.Refused, "no such passage|not plain text"):
                        self.plan(fake, {"old": old, "new": "replacement"})
        fake = FakeDocs(Tab("main", "Main", [
            segment("first", {"textRun": {"content": "\n", "suggestedDeletionIds": ["s3"]}}, "second\n")
        ]))
        with self.assertRaisesRegex(gdoc_edit.Refused, "suggestion|suggested"):
            self.plan(fake, {"old": "\nsecond", "new": " second"})

    def test_missing_ambiguous_and_touching_passages_are_refused(self):
        fake = FakeDocs(Tab("main", "Main", [segment("abcde abcde unique\n")]))
        for old, why in (("absent", "no such passage"), ("abcde", "there 2 times")):
            with self.subTest(old=old), self.assertRaisesRegex(gdoc_edit.Refused, why):
                self.plan(fake, {"old": old, "new": "new"})
        with self.assertRaisesRegex(gdoc_edit.Refused, "touches another"):
            self.plan(fake, {"old": "e u", "new": "e U"}, {"old": "nique", "new": "NIQUE"})

    def test_hidden_characters_and_size_limits_are_refused(self):
        for hidden in ("\x00", "\xad", "\u061c", "\u200b", "\u202e", "\ufeff", "\ue000"):
            with self.subTest(hidden=ord(hidden)), self.assertRaisesRegex(gdoc_edit.Refused, "does not show"):
                gdoc_edit.check_edits([{"old": "old", "new": "new" + hidden}])
        for edits, why in (([], "1 to 20"), (EDITS * 21, "1 to 20"),
                           ([{"old": "old", "new": "n" * 6000}], "6,000 characters")):
            with self.subTest(why=why), self.assertRaisesRegex(gdoc_edit.Refused, why):
                gdoc_edit.check_edits(edits)
        fake = FakeDocs(Tab("main", "Main", [segment("Opening " + "x" * 3000 + "\n")]))
        with self.assertRaisesRegex(gdoc_edit.Refused, "changed paragraphs are"):
            self.plan(fake, *EDITS)

    def test_terminal_newline_cannot_be_removed_or_used_to_append(self):
        fake = FakeDocs(Tab("main", "Main", [segment("last\n")]))
        for new, why in (("last", "last line break"), ("last\nextra", "after the last line break")):
            with self.subTest(new=new), self.assertRaisesRegex(gdoc_edit.Refused, why):
                self.plan(fake, {"old": "last\n", "new": new})

    def test_seeded_changes_match_preview_and_keep_original_words(self):
        rng = random.Random(71902)
        body = segment("initial\n")
        fake = self.serve(Tab("main", "Main", [body]))
        for trial in range(60):
            count = rng.randint(4, 18)
            words = [f"word{i}" for i in range(count)]
            old = " ".join(words)
            new_words = []
            for i, word in enumerate(words):
                new_words.extend(rng.choice(([word], [], [f"change{i}"], [f"added{i}", word])))
            new = " ".join(new_words) + " final"
            with self.subTest(trial=trial, old=old, new=new):
                fake.change(body, f"🧪 {old}.\nOutside.\n")
                kept = {word: body[2 + old.index(word):2 + old.index(word) + len(word)]
                        for word in words if word in new_words}
                [change] = self.execute(fake, {"old": old, "new": new})
                self.assertEqual(change, {"tab": "", "before": f"🧪 {old}.", "after": f"🧪 {new}."})
                self.assertEqual(body.text(), change["after"] + "\nOutside.\n")
                for word, elements in kept.items():
                    at = 2 + new.index(word)
                    with self.subTest(word=word):
                        self.assertTrue(all(actual is original for actual, original in
                                            zip(body[at:at + len(word)], elements, strict=True)),
                                        f"{word!r} was deleted and inserted again")

    def test_replacing_neighbors_preserves_the_word_between_them(self):
        body = segment("a b\n")
        fake = self.serve(Tab("main", "Main", [body]))
        kept = body[2]
        self.execute(fake, {"old": "a b", "new": "b z"})
        self.assertEqual(body.text(), "b z\n")
        self.assertIs(body[0], kept)

    def test_preview_includes_an_inserted_blank_paragraph(self):
        body = segment("Opening paragraph.\n")
        fake = self.serve(Tab("main", "Main", [body]))
        [change] = self.execute(fake, {"old": "Opening paragraph.", "new": "Opening paragraph.\n"})
        self.assertEqual(body.text(), "Opening paragraph.\n\n")
        self.assertEqual(change["after"] + "\n", body.text())


    def test_nothing_is_replaced_across_a_section_break(self):
        """Bug: the paragraphs around a section break read as neighbours, and the deletion took the break unseen."""
        def paragraph(start, text):
            return {"paragraph": {"elements": [{"startIndex": start, "textRun": {"content": text}}]}}
        doc = gdoc_edit.parse({"title": TITLE, "revisionId": "r", "tabs": [{"documentTab": {"body": {"content": [
            {"sectionBreak": {}}, paragraph(1, "A\n"), {"startIndex": 3, "sectionBreak": {}}, paragraph(4, "B\n")]}}}]})
        with self.assertRaisesRegex(gdoc_edit.Refused, "no such passage"):
            gdoc_edit.plan(doc, gdoc_edit.check_edits([{"old": "A\nB", "new": "Z"}]))
        _, requests = gdoc_edit.plan(doc, gdoc_edit.check_edits([{"old": "B", "new": "Z"}]))
        self.assertEqual(requests[-1]["deleteContentRange"]["range"], {"startIndex": 4, "endIndex": 5})

    def test_soft_break_paragraph_is_shown_whole(self):
        body = segment("red apple\x0bripens.\nNext.\n")
        [change] = self.plan(FakeDocs(Tab("main", "Main", [body])), {"old": "red", "new": "green"})[0]
        self.assertEqual(change, {"tab": "", "before": "red apple\nripens.", "after": "green apple\nripens."})

    def test_direction_marks_of_the_document_are_written_out_on_the_card(self):
        body = segment("pay \u202e001 now\n")
        [change] = self.plan(FakeDocs(Tab("main", "Main", [body])), {"old": "now", "new": "later"})[0]
        self.assertEqual(change["after"], "pay [U+202E]001 later")

    def test_two_long_unrelated_texts_plan_quickly(self):
        rng = random.Random(5)
        old, new = ("".join(rng.choice("ab. ") for _ in range(2900)) for _ in range(2))
        kept = gdoc_edit._pieces(old, new)
        out, at = "", 0
        for s, e, text in kept:
            out, at = out + old[at:s] + text, e
        self.assertEqual(out + old[at:], new)


class ApplyTest(GoogleCase):
    def setUp(self):
        super().setUp()
        self.fake = self.serve()
        self.body = self.fake.tabs[0].blocks[0]
        self.edits = gdoc_edit.check_edits(EDITS)
        self.changes, _ = gdoc_edit.plan(gdoc_edit.read(self.acct, FILE), self.edits)

    def apply(self):
        return gdoc_edit.apply(self.acct, FILE, self.edits, self.changes)

    def test_changed_paragraph_is_stale_and_writes_nothing(self):
        text = "Opening paragraph, with another edit.\nKeep this paragraph.\n"
        self.fake.change(self.body, text)
        with self.assertRaisesRegex(gdoc_edit.Stale, "paragraphs.*card"):
            self.apply()
        self.assertEqual(self.fake.batches, [])
        self.assertEqual(self.body.text(), text)

    def test_a_change_elsewhere_is_kept(self):
        self.fake.change(self.body, "A new first paragraph.\n" + ORIGINAL)
        self.apply()
        self.assertEqual(self.body.text(), "A new first paragraph.\nUpdated paragraph.\nKeep this paragraph.\n")

    def test_change_between_read_and_write_replans_on_the_new_revision(self):
        self.fake.before_batch[1] = lambda: self.fake.change(self.body, "Concurrent paragraph.\n" + ORIGINAL)
        self.apply()
        first, retry = self.fake.batches
        self.assertEqual([b["writeControl"]["requiredRevisionId"] for b in (first, retry)],
                         ["revision-1", "revision-2"])
        self.assertNotEqual(first["requests"], retry["requests"])
        self.assertEqual(self.fake.writes, [retry])
        self.assertEqual(self.body.text(), "Concurrent paragraph.\nUpdated paragraph.\nKeep this paragraph.\n")

    def test_missing_app_authorization_refuses_a_grant_and_an_existing_edit(self):
        self.fake.authorized = False
        with mock.patch.object(core, "change_gdocs_grants") as save:
            granted, refused = gdoc_edit.add("example", "work", [FILE], SECRETS)
        save.assert_not_called()
        self.assertEqual(granted, [])
        self.assertIn("only documents chosen in its file picker", refused[0])
        with self.assertRaisesRegex(google.AccountError, "chooses it again in Access"):
            self.apply()
        self.assertEqual(self.fake.batches, [])

    def test_disabled_api_names_the_cloud_console_page(self):
        self.fake.disabled = True
        console = r"console\.cloud\.google\.com/apis/api/docs\.googleapis\.com/overview"
        with self.assertRaisesRegex(google.AccountError, f"Google Docs API is off.*{console}"):
            self.apply()
        self.assertEqual(self.fake.batches, [])


class WriteDoorTest(GoogleCase):
    def test_generic_operator_account_writes_are_refused_before_transport(self):
        url = f"{google.GOOGLE_DOCS}/{FILE}:batchUpdate"
        with mock.patch.object(google, "urlopen") as transport:
            for write in (lambda: self.acct.post(url, {}), lambda: self.acct.patch(url, {}),
                          lambda: self.acct.upload("POST", url, b"{}", "application/json"),
                          lambda: self.acct.upload("PUT", url, b"{}", "application/json")):
                with self.assertRaises(google.ForbiddenWrite):
                    write()
        transport.assert_not_called()

    def test_generic_writes_cannot_claim_an_operator_press(self):
        url = f"{google.GOOGLE_DOCS}/{FILE}:batchUpdate"
        with mock.patch.object(google.Account, "token", return_value="fixture-token"), \
                mock.patch.object(google, "urlopen", side_effect=lambda *a, **k: FakeDocs.answer({})) as transport:
            for method, write in (
                ("post", lambda: self.acct.post(url, {}, pressed=True)),
                ("upload", lambda: self.acct.upload("POST", url, b"{}", "application/json", pressed=True)),
            ):
                with self.subTest(method=method):
                    with self.assertRaises(google.ForbiddenWrite):
                        write()
                    transport.assert_not_called()

    def test_dedicated_write_requires_a_file_revision_and_text_only_requests(self):
        insert = {"insertText": {"location": {"index": 1}, "text": "x"}}
        with mock.patch.object(google, "urlopen") as transport:
            for file, rev, requests in (
                (FILE, "revision-1", [{"replaceAllText": {}}]),
                (FILE, "revision-1", [{"insertText": {}, "updateTextStyle": {}}]),
                (FILE, "revision-1", []), (FILE, "", [insert]), ("../bad-file-id", "revision-1", [insert]),
            ):
                with self.subTest(file=file, rev=rev, requests=requests), self.assertRaises(google.ForbiddenWrite):
                    self.acct.edit_google_doc(file, rev, requests)
        transport.assert_not_called()

    def test_fake_rejects_bad_indices_atomically(self):
        body = segment("🌍 end\n")
        fake = self.serve(Tab("main", "Main", [body]))
        append = {"insertText": {"location": {"index": 1}, "text": "x"}}
        for start, end in ((1, 3), (8, 9), (1, 100)):
            with self.subTest(start=start, end=end), self.assertRaises(google.ApiError) as error:
                self.acct.edit_google_doc(FILE, fake.revision_id, [
                    append, {"deleteContentRange": {"range": {"startIndex": start, "endIndex": end}}},
                ])
            self.assertEqual(error.exception.status, 400)
            self.assertEqual(body.text(), "🌍 end\n")
        self.assertEqual(fake.writes, [])
        self.assertEqual(fake.revision_id, "revision-1")


class CardCase(test_app_api.AppTest):
    def setUp(self):
        super().setUp()
        self.fake = FakeDocs()
        self.body = self.fake.tabs[0].blocks[0]
        self.project = self.sup / "project"
        self.project.mkdir()
        self.cards = []
        self.enterContext(mock.patch.object(core, "PROJECT", self.project))
        self.enterContext(mock.patch.object(core, "secrets_env", return_value=SECRETS))
        self.enterContext(mock.patch.object(google, "urlopen", self.fake))
        self.enterContext(mock.patch("supervisor.telegram.reachable", return_value=""))
        self.orders = self.enterContext(mock.patch.object(broker.Broker, "_check_orders", return_value=(None, "")))
        self.enterContext(mock.patch.object(broker.Broker, "_deliver", side_effect=self.deliver))
        save_account()
        self.grant()
        self.b = self.make_broker(root=self.inst / "wisp", share=True)

    def make_broker(self, **kw):
        return broker.Broker("wisp", self.project, SECRETS, self.sup / "broker.log", **kw)

    def grant(self):
        core.change_gdocs_grants("wisp", lambda _: [GRANT])

    def deliver(self, to, file, content, kind, stamp, text, attachments, *, choices, topic, **kw):
        self.assertEqual(to, "operator")
        row = self.message(stamp.isoformat(), file, text, kind=kind, read=False, choices=choices, topic=topic, talk=None)
        (self.sup / "operator-inbox" / file).write_text(content)
        self.cards.append(row)

    def call(self, tool, args=None, *, b=None):
        return (b or self.b).call(tool, args or {})

    def propose(self, edits=EDITS, **kw):
        answer = self.call("gdoc_edit", {"id": HANDLE, "edits": edits, **kw})
        self.assertTrue(answer["ok"], answer)
        return outbox.of_card("wisp", self.cards[-1]["file"])

    def press(self, picked, *, status=200, mid="answer-1", bearer=True, **fields):
        response = self.api("/app/v1/chat/wisp/answer", "POST", {
            "cid": "from", "file": self.cards[-1]["file"], "picked": picked, "mid": mid, **fields,
        }, bearer=bearer)
        self.assertEqual(response.status, status, response.body)
        return json.loads(response.body)

    def item(self):
        return next(i for i in self.get("/app/v1/chat/wisp")["items"] if i.get("file") == self.cards[-1]["file"])

    def delivered(self):
        return "\n".join(p.read_text() for p in (self.inst / "wisp/inbox").glob("*.md"))


class BrokerTest(CardCase):
    def test_tools_are_granted_and_rechecked_after_revocation(self):
        def offered(b):
            return {s["function"]["name"] for s in b.tool_specs()} & set(broker.GDOC_TOOLS)

        core.change_gdocs_grants("wisp", lambda _: [])
        self.assertEqual(offered(self.b), set())
        self.grant()
        self.assertEqual(offered(self.b), {"gdoc_list", "gdoc_read", "gdoc_edit"})
        self.assertEqual(self.call("gdoc_list"), {"ok": True, "result": f"{HANDLE} · {TITLE}"})
        ungranted = self.call("gdoc_read", {"id": "work/ungranted00"})
        self.assertFalse(ungranted["ok"])
        self.assertIn("not a document chosen for you", ungranted["error"])
        core.change_gdocs_grants("wisp", lambda _: [])
        self.assertEqual(offered(self.b), set())
        for tool, args in (("gdoc_list", {}), ("gdoc_read", {"id": HANDLE}),
                           ("gdoc_edit", {"id": HANDLE, "edits": EDITS})):
            with self.subTest(tool=tool):
                self.assertIn("no Google Doc chosen", self.call(tool, args)["error"])
        self.assertEqual(self.fake.calls, [])

    def replay(self):
        return broker.ReplayBroker(
            "wisp", self.project, SECRETS, self.sup / "broker.log", state_root=self.inst / "wisp",
            start_commit="0", as_of=datetime(2026, 12, 24, tzinfo=timezone.utc), cache={},
            cache_lock=threading.Lock(), billed="wisp@trial:fixture", tools_log=self.sup / "trial.log",
        )

    def test_replay_and_exam_offer_no_docs_tools(self):
        replay = self.replay()
        exam = self.make_broker(root=self.inst / "wisp")
        self.assertLessEqual(set(broker.GDOC_TOOLS), battery.EXAM_OFF)
        for b in (replay, exam):
            self.assertFalse(set(broker.GDOC_TOOLS) & {s["function"]["name"] for s in b.tool_specs()})
            for tool, args in (("gdoc_read", {"id": HANDLE}), ("gdoc_edit", {"id": HANDLE, "edits": EDITS})):
                with self.subTest(broker=type(b).__name__, tool=tool):
                    self.assertFalse(self.call(tool, args, b=b)["ok"])
        self.assertEqual(self.fake.calls, [])
        self.assertEqual(self.cards, [])

    def test_direct_list_call_in_replay_cannot_read_live_grants(self):
        self.assertFalse(self.call("gdoc_list", b=self.replay())["ok"])

    def test_limits_and_read_pagination(self):
        self.fake.change(self.body, ORIGINAL + "x" * 6000 + "TAIL\n")
        page = self.call("gdoc_read", {"id": HANDLE})
        self.assertTrue(page["ok"], page)
        self.assertIn("offset=6000", page["result"])
        self.assertNotIn("TAIL", page["result"])
        next_page = self.call("gdoc_read", {"id": HANDLE, "offset": 6000})
        self.assertIn("TAIL\n", next_page["result"])
        for bad in (-1, 20000):
            self.assertFalse(self.call("gdoc_read", {"id": HANDLE, "offset": bad})["ok"])
        for _ in range(5):
            self.propose()
        result = self.call("gdoc_edit", {"id": HANDLE, "edits": EDITS})
        self.assertIn("at most 5 proposals", result["error"])
        self.assertEqual(len(self.cards), 5)
        for _ in range(20):
            self.assertTrue(self.call("gdoc_list")["ok"])
        self.assertIn("at most 30 Google Docs calls", self.call("gdoc_list")["error"])
        self.assertEqual(self.fake.batches, [])

    def test_proposal_refuses_overlong_note(self):
        result = self.call("gdoc_edit", {"id": HANDLE, "edits": EDITS, "note": "n" * 301})
        self.assertIn("note is at most 300 characters", result["error"])
        self.assertEqual(self.cards, [])
        self.assertEqual(self.fake.calls, [])

    def test_proposal_refuses_a_card_that_would_be_truncated(self):
        self.fake.change(self.body, "Opening " + "`" * 2400 + "\n")
        result = self.call("gdoc_edit", {"id": HANDLE, "edits": EDITS})
        self.assertIn("the change is too long for one card", result["error"])
        self.assertEqual(self.cards, [])
        self.orders.assert_not_called()
        self.assertEqual(self.fake.batches, [])

    def test_one_card_has_every_changed_paragraph_and_a_safe_fence(self):
        self.fake.change(self.body, "Opening ````` paragraph.\nUnchanged here.\nKeep this paragraph.\n")
        self.propose([*EDITS, {"old": "Keep", "new": "Retain"}], note="  Why   this  ")
        [card] = self.cards
        self.assertEqual(card["kind"], "question")
        self.assertEqual([o["label"] for o in card["choices"]["options"]], ["Apply", "Don't apply"])
        text = card["text"]
        fence = re.search(r"(?m)^(`{3,})literal$", text)[1]
        _, diff, footer = text.split(fence)
        self.assertTrue(diff.startswith("literal\n"))
        self.assertGreater(len(fence), max(len(run) for run in re.findall(r"`+", diff)))
        self.assertEqual(footer, "\n\nApply it to the document?")
        for line in ("- Opening ````` paragraph.", "+ Updated ````` paragraph.",
                     "- Keep this paragraph.", "+ Retain this paragraph."):
            self.assertIn(line, diff.splitlines())
        self.assertNotIn("Unchanged here.", diff)
        self.assertIn("Why this", text)
        self.orders.assert_called_once()
        self.assertEqual(self.orders.call_args.args[0], text)
        self.assertEqual(self.fake.batches, [])

    def test_standing_order_refusal_prevents_card_delivery(self):
        self.orders.side_effect = PermissionError("standing order refused")
        result = self.call("gdoc_edit", {"id": HANDLE, "edits": EDITS})
        self.assertIn("standing order refused", result["error"])
        self.orders.assert_called_once()
        self.assertEqual(self.cards, [])
        self.assertEqual(self.fake.batches, [])

    def test_broker_log_has_handles_and_sizes_without_document_text(self):
        self.fake.change(self.body, "PrivateOriginalToken.\n")
        read = self.call("gdoc_read", {"id": HANDLE})
        self.assertIn("PrivateOriginalToken", read["result"])
        self.propose([{"old": "PrivateOriginalToken", "new": "PrivateReplacementToken"}], note="PrivateNoteToken")
        self.assertFalse(self.call("gdoc_edit", {"id": HANDLE, "edits": [
            {"old": "PrivateRejectedToken", "new": "PrivateRejectedReplacement"},
        ]})["ok"])
        log = (self.sup / "broker.log").read_text()
        self.assertIn(HANDLE, log)
        self.assertIn("edits=1", log)
        self.assertNotIn("Private", log)

    def test_an_instance_cannot_apply(self):
        draft = self.propose()
        with self.assertRaises(outbox.Refused):
            outbox.sendable(draft, "api-1", "later")
        with mock.patch.object(google.Account, "edit_google_doc", autospec=True) as write:
            for tool in ("gchat_send", "gdoc_apply", "edit_google_doc"):
                with self.subTest(tool=tool):
                    self.assertFalse(self.call(tool, {"id": draft["id"]})["ok"])
        write.assert_not_called()
        self.assertEqual(self.fake.batches, [])


class AnswerTest(CardCase):
    def assert_feed(self, state, *, answer=None, said=None):
        item = self.item()
        shown = item["doc_edit"]
        applied = shown["applied"] if state == "applied" else None
        self.assertEqual(shown, {"state": state, "account": "work", "title": TITLE, "note": "",
                                 "url": f"https://docs.google.com/document/d/{FILE}/edit", "changes": CHANGES,
                                 "applied": applied, "said": said})
        if state == "applied":
            self.assertIsInstance(applied, str)
            datetime.fromisoformat(applied)
        self.assertEqual(item["open"], state == "pending")
        self.assertIsNone(item["draft"])
        if answer is None:
            self.assertIsNone(item["answer"])
        else:
            self.assertEqual(item["answer"]["picked"], answer)

    def test_apply_settles_and_repeating_mid_is_idempotent_across_devices(self):
        self.propose()
        self.assert_feed("pending")
        result = self.press([0])
        said = "The change is in the document."
        self.assertEqual(result["said"], said)
        self.assertIn(said, self.delivered())
        self.assertIn(f"> Change to your Google Doc “{TITLE}” (work)", self.delivered())
        self.assertNotIn("Opening paragraph.", self.delivered())      # the card's text is not told back
        self.assertEqual(self.body.text(), "Updated paragraph.\nKeep this paragraph.\n")
        device, secret = self.pair_app("second-device")
        bearer = f"Bearer {device}.{secret}"
        self.assertEqual(self.press([0], bearer=bearer), result)
        error = self.press([1], status=409, mid="answer-2", bearer=bearer)["error"]
        self.assertEqual(error["code"], "answered")
        self.assertEqual(len(self.fake.batches), 1)
        self.assertEqual(len(list((self.inst / "wisp/inbox").glob("*.md"))), 1)
        self.assert_feed("applied", answer=[0], said=said)

    def test_dont_apply_closes_the_proposal_without_writing(self):
        self.propose()
        self.press([1])
        self.assert_feed("discarded", answer=[1], said="Not applied.")
        self.assertIn("Not applied.", self.delivered())
        self.assertEqual(self.fake.batches, [])

    def test_words_alone_close_the_proposal_even_if_they_say_apply(self):
        self.propose()
        self.press([], other="Please apply it.")
        self.assert_feed("discarded", answer=[], said="Not applied.")
        self.assertIn("Please apply it.", self.delivered())
        self.assertEqual(self.fake.batches, [])

    def test_apply_with_other_text_is_refused_and_the_card_stays_open(self):
        self.propose()
        error = self.press([0], other="But change the wording", status=400)["error"]
        self.assertEqual(error["code"], "bad_answer")
        self.assertIn("Apply cannot include extra text", error["message"])
        self.assert_feed("pending")
        self.assertEqual(self.fake.batches, [])

    def test_stale_apply_closes_card_and_tells_the_instance_to_read_again(self):
        self.propose()
        self.fake.change(self.body, "Opening paragraph changed.\nKeep this paragraph.\n")
        said = "Nothing was changed: someone edited those paragraphs after this was proposed."
        self.assertEqual(self.press([0])["said"], said)
        self.assert_feed("stale", answer=[0], said=said)
        self.assertIn("Read it again with gdoc_read.", self.delivered())
        self.assertEqual(self.fake.batches, [])

    def test_revoked_grant_and_missing_scope_refuse_before_a_write(self):
        self.propose()
        core.change_gdocs_grants("wisp", lambda _: [])
        error = self.press([0], status=409)["error"]
        self.assertEqual(error["code"], "not_applied")
        self.assertIn("may no longer propose changes", error["message"])
        self.assert_feed("pending")
        self.grant()
        save_account(google.DRIVE_READONLY)
        error = self.press([0], status=502)["error"]
        self.assertEqual(error["fix"]["scope"], "drive.file")
        self.assertEqual(error["code"], "not_applied")
        self.assert_feed("pending")
        self.assertEqual(self.fake.batches, [])

    def test_google_500_keeps_the_card_open_and_a_retry_can_apply(self):
        self.propose()
        self.fake.fail_batch = 500
        error = self.press([0], status=502)["error"]
        self.assertEqual(error["code"], "not_applied")
        self.assertIn("Press Apply again", error["message"])
        self.assertNotIn(self.cards[-1]["file"], questions.answers())
        self.assert_feed("pending")
        self.assertEqual(self.body.text(), ORIGINAL)
        self.assertEqual(self.fake.writes, [])
        self.assertEqual(self.press([0])["said"], "The change is in the document.")
        self.assertEqual(len(self.fake.writes), 1)

    def test_lost_reply_keeps_card_open_then_retry_recognizes_the_write(self):
        self.propose()
        self.fake.lose_reply = True
        error = self.press([0], status=502)["error"]
        self.assertIn("Press Apply again", error["message"])
        self.assert_feed("pending")
        self.assertEqual(self.body.text(), "Updated paragraph.\nKeep this paragraph.\n")
        said = "The change is in the document."
        self.assertEqual(self.press([0])["said"], said)
        self.assertEqual(len(self.fake.batches), 1)
        self.assert_feed("applied", answer=[0], said=said)

    def test_retry_after_lost_reply_does_not_insert_a_blank_paragraph_twice(self):
        self.propose([{"old": "Opening paragraph.", "new": "Opening paragraph.\n"}])
        self.fake.lose_reply = True
        self.press([0], status=502)
        after_first_write = self.body.text()
        self.assertEqual(self.press([0])["said"], "The change is in the document.")
        self.assertEqual(self.body.text(), after_first_write)
        self.assertEqual(len(self.fake.batches), 1)

    def test_lost_reply_with_subsequent_changes_shows_unknown_without_writing_again(self):
        self.propose()
        self.fake.lose_reply = True
        self.press([0], status=502)
        self.fake.change(self.body, "Someone rewrote the paragraph.\nKeep this paragraph.\n")
        said = "Google's answer was lost, and SHAFT cannot tell whether this change went in. Check the document."
        self.assertEqual(self.press([0])["said"], said)
        self.assert_feed("unknown", answer=[0], said=said)
        self.assertEqual(len(self.fake.batches), 1)

    def test_retry_after_lost_reply_never_adds_a_paragraph_twice(self):
        """Bug: a paragraph added before one that stays could be planned again on the document that had it already."""
        self.propose([{"old": "Opening paragraph.", "new": "Added.\nOpening paragraph."}])
        self.fake.lose_reply = True
        self.press([0], status=502)
        self.fake.change(self.body, self.body.text() + "Someone's own line.\n")
        self.assertIn("cannot tell whether this change went in", self.press([0])["said"])
        self.assertEqual(self.body.text().count("Added."), 1)
        self.assertEqual(len(self.fake.batches), 1)

    def test_retry_after_a_failed_try_and_a_change_elsewhere_still_applies(self):
        self.propose()
        self.fake.fail_batch = 500
        self.press([0], status=502)
        self.fake.change(self.body, ORIGINAL + "Someone's own line.\n")
        self.assertEqual(self.press([0])["said"], "The change is in the document.")
        self.assertEqual(self.body.text(), "Updated paragraph.\nKeep this paragraph.\nSomeone's own line.\n")

    def test_dont_apply_after_a_lost_reply_does_not_say_it_was_not_applied(self):
        self.propose()
        self.fake.lose_reply = True
        self.press([0], status=502)
        self.assertNotIn("Not applied", self.press([1])["said"])
        self.assertIn("cannot tell whether this change went in", self.item()["doc_edit"]["said"])

    def test_a_read_that_fails_says_not_applied(self):
        self.propose()
        with mock.patch.object(gdoc_edit, "read", side_effect=OSError("offline")):
            error = self.press([0], status=502)["error"]
        self.assertIn("Not applied: OSError: offline", error["message"])

    def test_an_applied_change_that_cannot_be_noted_is_found_at_the_next_press(self):
        self.propose()
        real = outbox.update
        with mock.patch.object(outbox, "update", side_effect=lambda *a, **k: (_ for _ in ()).throw(OSError("disk full"))
                               if k.get("state") == "applied" else real(*a, **k)):
            error = self.press([0], status=502)["error"]
        self.assertNotIn("Not applied", error["message"])
        self.assertEqual(self.press([0])["said"], "The change is in the document.")
        self.assertEqual(len(self.fake.batches), 1)

    def test_a_card_attached_between_two_looks_is_still_a_proposal(self):
        """Bug: a notification built at that moment offered Apply without showing the change."""
        draft = self.propose()
        row = next(m for m in messages.history() if m["file"] == self.cards[-1]["file"])
        with mock.patch.object(outbox, "of_card", return_value=None):
            self.assertEqual(outbox.typed_of("wisp", row, "gdoc")["id"], draft["id"])

    def test_failed_paragraph_removal_does_not_claim_an_outside_edit_as_applied(self):
        self.propose([{"old": "Opening paragraph.", "new": ""}])
        self.fake.fail_batch = 500
        self.press([0], status=502)
        text = "Someone rewrote the paragraph.\nKeep this paragraph.\n"
        self.fake.change(self.body, text)
        result = self.press([0])
        self.assertEqual(self.fake.writes, [])
        self.assertEqual(self.body.text(), text)
        self.assertIn("cannot tell whether this change went in", result["said"])
        self.assertEqual(self.item()["doc_edit"]["state"], "unknown")

    def test_delivery_refusal_after_write_still_records_the_answer(self):
        self.propose()
        with mock.patch.object(messages, "deliver_background", side_effect=OSError("Inbox unavailable")):
            result = self.press([0])
        self.assertIn("The change is in the document.", result["said"])
        self.assertIn("wisp was not told: could not put it in wisp's inbox: Inbox unavailable", result["said"])
        self.assert_feed("applied", answer=[0], said="The change is in the document.")
        self.assertEqual(self.press([0]), result)
        self.assertEqual(len(self.fake.batches), 1)

    def test_conversation_save_failure_after_write_still_records_the_answer(self):
        self.propose()
        with mock.patch.object(web_chat, "save", side_effect=OSError("cannot save Main conversation")):
            try:
                result = self.press([0])
            finally:
                self.assertEqual(len(self.fake.writes), 1)
        self.assertIn("The change is in the document.", result["said"])
        self.assertIn("cannot save Main conversation", result["said"])
        self.assert_feed("applied", answer=[0], said="The change is in the document.")
        self.assertEqual(len(self.fake.batches), 1)

    def test_notification_and_waiting_list_link_to_card_without_apply_button(self):
        self.propose()
        row = next(m for m in messages.history() if m["file"] == self.cards[-1]["file"])
        self.assertNotIn("question", web_alerts.event(row))
        item = next(i for i in self.get("/app/v1/waiting")["items"] if i.get("file") == row["file"])
        self.assertIsNone(item["choices"])
        self.assertEqual(item["cid"], "from")
        self.assertEqual(self.item()["choices"]["options"][0]["label"], "Apply")


class PickerTest(GoogleCase):
    def pick(self, params, *, address=ADDRESS):
        fake = self.serve()
        fake.address = address
        opened = []

        def open_url(url):
            opened.append(parse_qs(urlsplit(url).query))
            query = urlencode({"state": opened[0]["state"][0], **params})
            handler = server.call_args.args[1].__new__(server.call_args.args[1])
            handler.path = "/?" + query
            handler.wfile = io.BytesIO()
            handler.send_response = mock.Mock()
            handler.send_header = mock.Mock()
            handler.end_headers = mock.Mock()
            handler.do_GET()

        with mock.patch.object(google, "SerialLocalServer") as server, mock.patch.object(google.threading, "Thread"), \
                mock.patch.object(google, "_save_account") as save:
            server.return_value.server_address = ("127.0.0.1", 12345)
            try:
                return google.pick_documents("work", SECRETS, file=FILE, open_url=open_url, timeout_s=0, announce=False)
            finally:
                save.assert_not_called()
                [query] = opened
                self.assertEqual(query["scope"], [google.DRIVE_FILE])
                self.assertEqual(query["trigger_onepick"], ["true"])
                self.assertEqual(query["access_type"], ["online"])
                self.assertEqual(query["file_ids"], [FILE])
                self.assertNotIn("include_granted_scopes", query)

    def test_picker_does_not_replace_the_saved_login(self):
        path = self.sup / "google/work.json"
        before = path.read_bytes()
        stamp = path.stat().st_ino, path.stat().st_mtime_ns
        self.assertEqual(self.pick({"code": "picker-code", "picked_file_ids": FILE + ",another_doc0"}),
                         [FILE, "another_doc0"])
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual((path.stat().st_ino, path.stat().st_mtime_ns), stamp)

    def test_picker_refuses_a_different_account_empty_selection_and_cancellation(self):
        for params, address, why in (
            ({"code": "code", "picked_file_ids": FILE}, "other@example.com", "chosen as other@example.com"),
            ({"code": "code"}, ADDRESS, "no document was chosen"),
            ({"error": "access_denied"}, ADDRESS, "Google refused the login: access_denied"),
        ):
            with self.subTest(why=why), self.assertRaisesRegex(google.AccountError, why):
                self.pick(params, address=address)
