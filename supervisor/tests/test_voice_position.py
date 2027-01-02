"""The boundary of an interrupted spoken reply, from the app to the next request."""
from __future__ import annotations

import json
import re
import threading
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from supervisor import broker, runner, spoken_words, web_chat, web_views
from supervisor.tests.test_app_api import AppTest, CID, turn
from supervisor.tests.test_voice_session import WarmFixture
from supervisor.tests.test_voice_stream import VoiceTest, voice_turn

POSITION = "/app/v1/chat/wisp/voice/position"
AUDIO_LOG = "/app/v1/chat/wisp/voice/log"
TS = "2026-12-01T10:00:00"


def report(cid=CID, reply="reply-1", **fields):
    return {"cid": cid, "reply": reply, "before": "", "heard": "", "cut": "", "cut_heard": "", "why": "end", **fields}


class PositionTest(AppTest):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(web_chat, "_warm_requests", {}))
        self.enterContext(mock.patch.object(web_chat, "_cut_here", {}))
        self.enterContext(mock.patch.object(web_chat, "_voice_audio_trim_at", web_chat.VOICE_AUDIO_TRIM_BYTES))

    def running(self):
        self.chat([turn("user", TS, "Question", via="voice")], state="replying",
                  reply={"started": TS, "turn_start": 1})
        relay = web_chat.Relay(CID)
        self.enterContext(mock.patch.dict(web_chat._relays, {CID: relay}))
        return relay

    def saved(self, content, **fields):
        return self.chat([turn("user", TS, "Question"), turn("assistant", TS, content, reply_id="reply-1", **fields)])

    def position(self, **fields):
        self.assertEqual(self.get(POSITION, method="POST", data=report(**fields)), {"kept": True})
        return web_chat.load(CID)["turns"][-1]

    def test_running_report_then_stop_saves_the_words_even_without_an_answer(self):
        relay = self.running()
        warmed = threading.Event()
        with mock.patch.object(web_chat, "warm_voice", side_effect=lambda *a, **k: warmed.set()) as warm:
            self.position(reply=relay.id, before="Earlier.", heard="Hello. ", cut="Next sentence.", cut_heard="Next", why="stop")
            warm.assert_not_called()
            self.position(reply=relay.id, heard="Second report")
            self.get("/app/v1/chat/wisp/stop", method="POST", data={"cid": CID})
            web_chat._finish(relay, "", [], None, None)
            self.assertTrue(warmed.wait(2))
        answer = web_chat.load(CID)["turns"][-1]
        text = "Earlier.\n\nHello. Next"
        self.assertEqual(answer["content"], text)
        self.assertEqual(answer["reply_id"], relay.id)
        self.assertEqual({k: v for k, v in answer["spoken"].items() if k != "at"},
                         {"text": text, "chars": len(text), "exact": False, "why": "stop"})
        self.assertTrue(answer["spoken"]["at"])
        self.assertIs(warm.call_args.kwargs["changed"], True)
        self.assertEqual(relay.events[-2]["text"], text)

    def test_position_racing_finish_finds_the_saved_turn_before_the_relay_is_removed(self):
        relay = self.running()
        saved = threading.Event()
        proceed = threading.Event()
        close = relay.close_stream

        def hold(*args):
            saved.set()
            proceed.wait(3)
            close(*args)

        with mock.patch.object(relay, "close_stream", side_effect=hold):
            worker = threading.Thread(target=web_chat._finish, args=(relay, "One. Two.", [], None, None))
            worker.start()
            try:
                self.assertTrue(saved.wait(2))
                self.assertIs(web_chat._relays[CID], relay)
                answer = self.position(reply=relay.id, heard="One.")
                self.assertEqual(answer["spoken"]["chars"], 4)
            finally:
                proceed.set()
                worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertEqual(web_chat.load(CID)["turns"][-1], answer)

    def test_saved_report_does_not_change_written_answer_or_leak_into_requests(self):
        self.saved("One. SECRET REMAINDER", marked="[tone]One. SECRET REMAINDER", tag="[voice] ")
        with mock.patch.object(web_chat, "_warm_after_position"):
            answer = self.position(heard="One.", why="speech")
        self.assertEqual(answer["content"], "One. SECRET REMAINDER")
        self.assertEqual(answer["spoken"]["chars"], 4)
        self.assertEqual(self.position(heard="One. SECRET REMAINDER"), answer)
        chat = web_chat.load(CID)
        chat["turns"].append(turn("user", TS, "Continue", via="voice"))
        web_chat.save(chat)
        chat = web_chat.load(CID)  # a fresh read of the saved chat, independent of the relay
        with mock.patch.dict(web_chat._relays, clear=True), mock.patch.dict(web_chat._streams, clear=True):
            for voiced in (True, False):
                messages = web_chat._api_messages(chat, voiced=voiced)
                self.assertNotIn("SECRET REMAINDER", json.dumps(messages))
                self.assertNotIn("[voice]", json.dumps(messages))
                self.assertNotIn("[tone]", json.dumps(messages))
                self.assertTrue(messages[-2]["content"].startswith("One.\n\n[Interrupted here:"))
            other = self.chat([turn("user", TS, "Other")], cid="web-other")
            digest = web_chat._api_messages(other)[0]["content"]
            self.assertIn("/ me: One.", digest)
            self.assertNotIn("SECRET REMAINDER", digest)
        reader = broker.Broker.__new__(broker.Broker)
        reader.name, reader.as_of, reader.thread_reads = "wisp", None, {}
        thread = reader._read_thread(CID)
        self.assertIn("[Written in the chat, not heard aloud:]\nSECRET REMAINDER", thread)

    @staticmethod
    def said(chat, **kwargs):
        """The conversation of the request, without the notes before it."""
        return [m for m in web_chat._api_messages(chat, **kwargs) if m["role"] != "system"]

    def interrupted(self, why="speech"):
        self.saved("One. Two.", marked="[tone]One. Two.", tag="[voice] ")
        with mock.patch.object(web_chat, "_warm_after_position"):
            self.position(heard="One.", why=why)
        return web_chat.load(CID)

    def test_spoken_followup_omits_the_remainder(self):
        chat = self.interrupted()
        chat["turns"].append(turn("user", TS, "Continue", via="voice"))
        text = self.said(chat)[1]["content"]
        self.assertNotIn("Two.", text)
        self.assertIn("read_thread shows it.", text)

    def test_typed_followup_includes_the_labelled_remainder(self):
        chat = self.interrupted(why="stop")
        chat["turns"].append(turn("user", TS, "About the second sentence"))
        text = self.said(chat)[1]["content"]
        self.assertIn("[Written in the chat, not heard aloud:]\nTwo.", text)
        self.assertNotIn("[tone]", text)
        self.assertNotIn("[voice]", text)
        self.assertNotIn("read_thread shows it.", text)

    def test_typed_then_spoken_followup_still_includes_the_remainder(self):
        chat = self.interrupted()
        chat["turns"].extend([turn("user", TS, "About the second sentence"),
                              turn("assistant", TS, "Yes."),
                              turn("user", TS, "Continue", via="voice")])
        text = self.said(chat)[1]["content"]
        self.assertIn("[Written in the chat, not heard aloud:]\nTwo.", text)

    def test_end_includes_the_remainder_even_for_spoken_followup_or_warmup(self):
        chat = self.interrupted(why="end")
        self.assertIn("[Written in the chat, not heard aloud:]\nTwo.",
                      self.said(chat, voiced=True)[1]["content"])
        chat["turns"].append(turn("user", TS, "Continue", via="voice"))
        self.assertIn("[Written in the chat, not heard aloud:]\nTwo.", self.said(chat)[1]["content"])

    def test_warmup_ignores_hidden_and_retried_turns_and_sees_only_heard_text(self):
        chat = self.interrupted()
        chat["turns"].extend([turn("user", TS, "Hidden", hidden=True), turn("user", TS, "Retried", retried=True)])
        with mock.patch.object(web_chat, "_post", return_value=(200, {})) as post:
            web_chat.warm_voice(chat)
        warm = post.call_args.args[2]
        text = warm["history"][1]["content"]
        self.assertNotIn("Two.", text)
        self.assertIn("read_thread shows it.", text)
        self.assertIn("[Written in the chat, not heard aloud:]\nTwo.",
                      self.said(chat, voiced=False)[1]["content"])

    def test_late_typed_interjection_counts_as_after_the_interrupted_answer(self):
        chat = self.interrupted()
        chat["turns"].insert(1, turn("user", TS, "About the second sentence", after=2))
        chat["turns"].append(turn("user", TS, "Continue", via="voice"))
        text = self.said(chat)[1]["content"]
        self.assertIn("[Written in the chat, not heard aloud:]\nTwo.", text)

    def test_idle_report_warms_the_updated_history_once(self):
        self.saved("One. SECRET REMAINDER")
        posted = threading.Event()
        def post(chat, route, body, timeout):
            posted.set()
            return 200, {}

        with mock.patch.object(web_chat, "_post", side_effect=post) as call:
            self.position(heard="One.", why="speech")
            self.assertTrue(posted.wait(2))
            self.position(heard="One. SECRET REMAINDER", why="stop")
        call.assert_called_once()
        _, route, body = call.call_args.args
        self.assertEqual(route, "warm")
        self.assertIs(body["changed"], True)
        self.assertNotIn("SECRET REMAINDER", json.dumps(body))
        self.assertIn("One.\\n\\n[Interrupted here:", json.dumps(body))

    def test_a_reply_with_nothing_to_say_keeps_the_position_reported(self):
        """Bug guarded: an empty `aloud` was read as speech heard to its end, or broke the report."""
        for heard, chars in (("", 0), ("One.", 4)):
            with self.subTest(heard=heard):
                self.saved("One. Two", aloud="", note="stopped by you", note_kind="stopped")
                spoken = self.position(heard=heard, cut="", cut_heard="", why="stop")["spoken"]
                self.assertEqual((spoken["text"], spoken["chars"]), (heard, chars))

    def test_end_does_not_prepare_another_reply(self):
        self.saved("One. Two.")
        with mock.patch.object(web_chat.threading, "Thread") as thread:
            self.position(why="end")
        thread.assert_not_called()

    def test_stopped_empty_answer_with_nothing_heard_keeps_the_turn(self):
        relay = self.running()
        self.position(reply=relay.id, why="end")
        relay.stop()
        web_chat._finish(relay, "", [], None, None)
        chat = web_chat.load(CID)
        self.assertEqual(chat["turns"][-1]["spoken"]["text"], "")
        messages = web_chat._api_messages(chat)
        self.assertEqual(messages[-1]["role"], "assistant")
        self.assertEqual(messages[-1]["content"], "[Interrupted here: the operator closed the voice conversation before any of it was heard.]")
        self.assertEqual(self.get(f"/app/v1/chat/wisp/{CID}")["items"][-1]["spoken"]["line"],
                         "Interrupted before any of it was heard aloud")

    def test_narration_only_does_not_count_toward_final_answer(self):
        self.saved("The answer.")
        with mock.patch.object(web_chat, "_warm_after_position"):
            t = self.position(before="Let me look.", why="speech")
        self.assertEqual((t["spoken"]["text"], t["spoken"]["chars"]), ("Let me look.", 0))
        self.assertNotIn("The answer.", web_chat._api_messages(web_chat.load(CID), voiced=True)[-1]["content"])

    def test_source_whitespace_tag_and_partial_sentence_match(self):
        self.saved("First\n  sentence. Next part.", tag="[voice] ")
        t = self.position(heard="  **[voce]** First sentence. ", cut="Next part.", cut_heard="Next")
        self.assertEqual(t["spoken"]["chars"], len("First\n  sentence. Next"))
        self.assertFalse(t["spoken"]["exact"])
        self.assertIn("[Written in the chat, not heard aloud:]\npart.", web_chat.dialogue(web_chat.load(CID))[-1][2])

    def test_unmatched_text_has_unknown_boundary_and_all_written_text_labelled(self):
        self.saved("Unheard answer.")
        with mock.patch.object(web_chat, "_warm_after_position"):
            t = self.position(heard="A different step.", why="speech")
        self.assertIsNone(t["spoken"]["chars"])
        self.assertNotIn("Unheard answer.", web_chat._api_messages(web_chat.load(CID), voiced=True)[-1]["content"])
        self.assertIn("[Written in the chat, not heard aloud:]\nUnheard answer.", web_chat.dialogue(web_chat.load(CID))[-1][2])

    def test_whole_answer_heard_records_no_interruption_and_first_report_wins(self):
        self.saved("One. Two.")
        full = self.position(heard="One. ", cut="Two.", cut_heard="Two.")
        self.assertNotIn("spoken", full)
        self.assertEqual(self.position(heard="One."), full)
        self.assertEqual(web_chat._api_messages(web_chat.load(CID))[-1]["content"], "One. Two.")

    def test_uninterrupted_reply_preserves_request_bytes(self):
        relay = self.running()
        chat = web_chat.load(CID)
        chat["cowork"] = "2026-12-01"
        web_chat.save(chat)
        web_chat._finish(relay, "[voice] Hello.", [], None, None, marked="[voice] [tone]Hello.")
        chat = web_chat.load(CID)
        self.assertEqual(chat["turns"][-1]["reply_id"], relay.id)
        self.assertNotIn("spoken", chat["turns"][-1])
        for voiced, expected in ((True, "[voice] [tone]Hello."), (False, "[voice] Hello.")):
            self.assertEqual(json.dumps(web_chat._api_messages(chat, voiced=voiced)).encode(),
                             json.dumps([{"role": "user", "content": "Question"}, {"role": "assistant", "content": expected}]).encode())

    def test_feed_and_web_escape_the_heard_tail(self):
        heard = "Zero Earlier One <script> two three four five six seven"
        self.saved(heard + " eight nine. More.")
        self.position(heard=heard)
        feed = self.get(f"/app/v1/chat/wisp/{CID}")
        item = feed["items"][-1]
        self.assertEqual(item["spoken"], {"chars": len(heard),
                                         "exact": True, "why": "end", "line": "Interrupted aloud after “…One <script> two three four five six seven”"})
        page = web_views.feed_html(web_chat.feed("wisp", CID))
        self.assertIn("Interrupted aloud after “…One &lt;script&gt; two three four five six seven”", page)
        self.assertNotIn("<script>", page)

    def test_marker_variants(self):
        rest = " The rest is only written in the chat: do not assume they read it."
        for why, exact, text, chars, content, expected in (
            ("speech", True, "One.", 4, "One. Two.", "the operator talked over me while I was saying this aloud and heard nothing after it." + rest),
            ("stop", False, "One", 3, "One two.", "the operator told me to stop while I was saying this aloud and heard nothing after it. The last words are an estimate." + rest),
            ("end", True, "One.", 4, "One.", "the operator closed the voice conversation while I was saying this aloud and heard nothing after it."),
            ("speech", True, "", 0, "One.", "the operator talked over me before any of it was heard." + rest),
        ):
            with self.subTest(why=why, exact=exact, text=text):
                t = {"content": content, "spoken": {"text": text, "chars": chars, "why": why, "exact": exact}}
                for omit in (True, False):
                    remainder = content[chars:]
                    marker = "[Interrupted here: " + expected + (" read_thread shows it." if omit and remainder else "") + "]"
                    rendered = (text + "\n\n" if text else "") + marker
                    if not omit and remainder:
                        rendered += "\n\n[Written in the chat, not heard aloud:]\n" + remainder.lstrip()
                    self.assertEqual(web_chat._spoken_text(t, omit), rendered)

    def test_after_a_false_interruption_the_work_is_asked_about_never_repeated(self):
        chat = self.interrupted()
        chat["turns"][-1].update(note="stopped by you", note_kind="stopped", activity=[
            "waiting · my turn", "⚙ web_search {\"query\": \"tides\"}", "✓ web_search", "⚙ send_message {\"text\": \"Hi\"}"])
        chat["turns"].append(turn("user", TS, "I had not spoken", via="voice"))
        messages = web_chat._api_messages(chat)
        self.assertEqual([m["content"] for m in messages].count(web_chat.NOT_SPOKEN_NOTE), 1)
        self.assertEqual(messages[-1]["content"], "I had not spoken")
        self.assertIn('Started by then: web_search (returned); send_message (no result seen). '
                      "Something more may have been.]", messages[-2]["content"])

    def test_an_answer_only_talked_over_says_nothing_of_stopped_work(self):
        chat = self.interrupted()
        chat["turns"].append(turn("user", TS, "Go on", via="voice"))
        self.assertNotIn("Started by then", json.dumps(web_chat._api_messages(chat)))
        self.assertIn("nothing I know of", web_chat._work_stopped({}))

    def test_of_two_calls_at_once_none_is_said_to_have_returned(self):
        said = web_chat._work_stopped({"activity": ["⚙ remind {}", "⚙ remind {}", "✓ remind"]})
        self.assertEqual(said.count("remind (no result seen)"), 2)
        self.assertNotIn("returned", said)

    def test_an_end_whose_start_was_not_kept_is_not_given_to_a_later_call(self):
        lines = ["⚙", "⚙ remind {}", "✓", "✓ remind"]
        kept = ["thinking"] * (web_chat.ACTIVITY_KEPT - len(lines)) + lines
        self.assertIn("Started by then: remind (no result seen).", web_chat._work_stopped({"activity": kept}))
        self.assertIn("Started by then: remind (returned).", web_chat._work_stopped({"activity": lines}))

    def test_the_note_on_false_interruptions_comes_only_with_one(self):
        chat = self.interrupted(why="stop")
        chat["turns"].append(turn("user", TS, "Go on", via="voice"))
        self.assertNotIn(web_chat.NOT_SPOKEN_NOTE, [m["content"] for m in web_chat._api_messages(chat)])

    # In the car a pause ends the message while the operator only stopped to think: what they say next, before a word of the
    # answer was heard, completes it. Taken as a message of its own, the answer missed the first half.
    CAR = {"on": "carplay"}

    def paused(self, *said, content="", why="speech", heard="", surface=None, resumed=2, came=5, close=False, **answer):
        """What was said in the car, each piece but the last followed by an answer cut before it was heard: the operator
        spoke again after `resumed` seconds, and that piece came `came` seconds later. `close`: Talk was closed between."""
        at, chat = datetime.fromisoformat(TS), self.chat([])
        for k, words in enumerate(said):
            piece = turn("user", at.isoformat(), words, shown=words, via="voice", surface=surface or self.CAR, mid=f"m{k}")
            if went_on := web_chat._goes_on(chat, piece):
                piece["went_on"] = went_on
            chat["turns"].append(piece)
            if k < len(said) - 1:
                at += timedelta(seconds=resumed)
                chat["turns"].append(turn(
                    "assistant", TS, content, **{"note": "stopped by you", "note_kind": "stopped", "reply_id": f"r{k}", **answer},
                    spoken={"text": heard, "chars": 0, "exact": True, "why": why, "at": at.isoformat()}))
                web_chat._talked_over(CID, {"why": why, "reply": f"r{k}"}, None)
                if close:
                    web_chat._cut_here.pop(CID)
                at += timedelta(seconds=came)
        web_chat.save(chat)
        return chat

    def joined(self, *said, **kw):
        return self.said(self.paused(*said, **kw))[-1]["content"] == " ".join(said)

    def test_words_that_stand_alone_are_never_joined(self):
        """Bug guarded (pre-gate review): "write to Ann that I am coming", then "no", was read as one sentence."""
        self.assertTrue(self.joined("Scrivi ad Anna", "che arrivo"))
        for second in ("no", "No.", "stop", "Basta!", "ok", "lascia stare", "Lascia stare, grazie", "anzi no", "Lasciamo stare.", "fa niente", "no, non scriverle", "sì",
                       "never mind", "forget it", "wait"):
            with self.subTest(second=second):
                self.assertFalse(self.joined("Scrivi ad Anna che arrivo", second))
        for first in ("Sì", "ok", "Va bene.", "No, grazie", "yes"):
            with self.subTest(first=first):
                self.assertFalse(self.joined(first, "scrivi ad Anna"))

    def test_the_apps_and_the_server_know_the_same_words(self):
        source = next(Path(__file__).resolve().parents[2].glob("apps/shaft/**/Voice/SpokenNoise.swift")).read_text()
        listed = source.split("static let interrupting: Set<String> = [", 1)[1].split("]", 1)[0]
        self.assertEqual(set(re.findall(r'"([^"]+)"', listed)), spoken_words.INTERRUPTING)

    def test_only_what_is_said_within_seconds_in_the_same_talk_is_joined(self):
        """Bug guarded (pre-gate review): a message nine minutes later was joined, also after Talk was closed or the server
        restarted."""
        self.assertTrue(self.joined("Book the table", "for four", resumed=3))
        for case in ({"resumed": 4}, {"resumed": 540}, {"came": 540}, {"came": 10}, {"close": True}):
            with self.subTest(**case):
                self.assertFalse(self.joined("Book the table", "for four", **case))

    def test_closing_talk_forgets_what_was_cut_in_it(self):
        chat = self.paused("Book the table", "")
        chat["turns"].pop()
        web_chat.save(chat)
        self.assertEqual(web_chat._may_go_on(chat)["said"], "Book the table")
        with mock.patch.object(web_chat, "_run_voice_warm"):
            web_chat.schedule_voice_warm(chat, "", True)
        self.assertEqual(web_chat._may_go_on(chat), {})
        web_chat._talked_over(CID, {"why": "speech", "reply": "r0"}, web_chat._warm_requests[CID])   # reported after it
        self.assertEqual(web_chat._may_go_on(chat), {})

    def test_two_words_sent_as_one_confirm_no_unheard_draft(self):
        """Bug guarded (pre-gate review): "ok" and "thanks", joined while the reply stopped, passed."""
        chat = self.paused("Write hi to Ann", "")
        chat["turns"].pop()
        chat["queued"] = [turn("user", TS, w, shown=w, via="voice", surface=self.CAR, mid=w) for w in ("ok", "thanks")]
        self.assertTrue(web_chat._flush_queue(chat))
        self.assertEqual(chat["turns"][-1]["shown"], "ok\n\nthanks")
        self.assertEqual(web_chat.message_began(chat), TS)

    def test_an_answer_nobody_says_was_heard_counts_as_unheard_in_the_car(self):
        """Bug guarded (pre-gate review): without a network the app never says what was heard."""
        chat = self.paused("Write hi to Ann", "ok")
        answer = chat["turns"][1]
        del answer["spoken"]
        self.assertEqual(web_chat.message_began(chat), TS)
        answer["position_reported"] = True                       # heard to its end
        self.assertEqual(web_chat.message_began(chat), "")
        del answer["position_reported"]
        chat["turns"][0]["heard"] = {"total_s": 3}
        self.assertEqual(web_chat.message_began(chat), "")

    def test_a_clear_request_or_a_new_talk_ends_the_wait(self):
        """Bug guarded (pre-gate review): "send that draft", two hours later in another Talk, was refused."""
        later = {"resumed": 7200}
        for words in ("send that draft", "Send it now, please.", "Yes, send it.", "send", "manda quella bozza", "Mandala pure.", "invialo",
                      "Sì, manda il messaggio adesso", "ok spedisci", "Va bene, inviala, grazie"):
            with self.subTest(words=words):
                self.assertEqual(web_chat.message_began(self.paused("Write hi to Ann", words, **later)), "")
        for words in ("ok", "in Italian", "l'hai mandata?", "una domanda",
                      # forbidden or put off, done by himself, asked, or about something else
                      "non inviarla", "non mandarla ancora", "aspetta a mandarla", "prima di inviarla cambiala", "don't send it",
                      "do not send it", "no, mandala", "mandala domani", "send it later", "la mando io", "I'll send it myself",
                      "la manda Anna", "la mandi?", "la mandi", "manda quella bozza?", "did you send it?", "send it?",
                      "mandami il meteo", "manda un messaggio a Bob", "send me the weather", "mandarino"):
            with self.subTest(words=words):
                chat = self.paused("Write hi to Ann", words, **later)
                self.assertEqual(web_chat.message_began(chat), TS)
                chat["turns"][1]["talk_closed"] = "after"
                self.assertEqual(web_chat.message_began(chat), "")
        self.assertEqual(web_chat.message_began(self.paused("Write hi to Ann", "and send it")), TS)     # a piece: the same message

    def test_a_piece_still_queued_is_no_newer_than_its_first_words(self):
        """Bug guarded (pre-gate review): until it went it counted as words after a correction made from the first piece."""
        from supervisor import superseded
        chat = self.paused("Never write to Ann", "")
        chat["turns"].pop()
        late = (datetime.fromisoformat(TS) + timedelta(seconds=4)).isoformat()
        rule = {"when": (datetime.fromisoformat(TS) + timedelta(seconds=1)).isoformat()}
        for words, want in (("about work", []), ("no", ["no"])):
            with self.subTest(words=words):
                chat["queued"] = [turn("user", late, words, shown=words, via="voice", surface=self.CAR, mid="q")]
                web_chat.save(chat)
                self.assertEqual([w["text"] for w in superseded.words_since("wisp", rule)], want)

    def test_what_was_queued_while_the_reply_stopped_goes_on_too_unless_a_piece_stands_alone(self):
        for pieces, want in ((("for four", "on Friday"), True), (("for four", "no"), False)):
            with self.subTest(pieces=pieces):
                chat = self.paused("Book the table", "")
                chat["turns"].pop()
                at = (datetime.fromisoformat(TS) + timedelta(seconds=4)).isoformat()
                chat["queued"] = [turn("user", at, w, shown=w, via="voice", surface=self.CAR, mid=w) for w in pieces]
                self.assertTrue(web_chat._flush_queue(chat))
                self.assertEqual(bool(chat["turns"][-1].get("went_on")), want)
                self.assertEqual(web_chat._said_in_car(chat["turns"][-1]), want)       # nor does it begin a longer one

    def test_the_rest_of_a_message_is_joined_as_it_arrives(self):
        """The whole way: the app's report of the cut, then the message it sends."""
        for words, want in (("for four", "Book the table for four"), ("no", "no")):
            with self.subTest(words=words), mock.patch.object(web_chat, "_start"), \
                    mock.patch.object(web_chat, "_warm_after_position"), mock.patch.object(web_chat, "_now") as now:
                self.chat([turn("user", TS, "Book the table", shown="Book the table", via="voice", surface=self.CAR),
                           turn("assistant", TS, "", reply_id="reply-1", note="stopped by you", note_kind="stopped")])
                now.return_value = (datetime.fromisoformat(TS) + timedelta(seconds=2)).isoformat()
                self.position(why="speech")
                now.return_value = (datetime.fromisoformat(TS) + timedelta(seconds=6)).isoformat()
                web_chat._send("wisp", "ann@example.com", words, [], voice=True, cid=CID, surface=self.CAR)
                self.assertEqual(self.said(web_chat.load(CID))[-1]["content"].split("\n")[0], want)

    def test_a_permission_rests_on_the_whole_message_from_when_it_began(self):
        """Bug guarded (Codex review): "under no circumstances" and then "press Buy" was judged as "press Buy" alone; an
        order or a correction made between the two counted as older than his words."""
        from supervisor import superseded
        chat = self.paused("Under no circumstances", "press Buy")
        chat.update(state="replying", reply={"started": TS, "asked": [2]})
        web_chat.save(chat)
        b = broker.Broker.__new__(broker.Broker)
        b.name, b.talk_id, b.page_reply, b.as_of = "wisp", "api-1", False, None
        with mock.patch.object(broker.Broker, "_own_thread", return_value=CID):
            _, chat, own = b._request_turns("browser_act")
        asked, _, context = b._request_context(chat, own)
        self.assertEqual((asked, own[0]["sent_at"]), ("Under no circumstances press Buy", TS))
        self.assertNotIn("press Buy", [c["text"] for c in context])
        entries = [e for e in superseded._entries("wisp", None) if e["his"]]
        self.assertEqual([(e["text"], f"{e['at']:%H:%M:%S}") for e in entries],
                         [("Under no circumstances", TS[-8:]), ("Under no circumstances press Buy", TS[-8:])])

    def test_retry_sends_the_whole_message_and_joins_no_other(self):
        """Bug guarded (Codex review): an older failure retried later was joined to whatever message came before it."""
        chat = self.paused("Book the table", "for four")
        self.assertEqual(web_chat._retry_request(chat["turns"], {"asked": [2]}, 3)[0], "Book the table for four")
        other = [turn("user", TS, "Order pizzas", shown="Order pizzas"), turn("assistant", TS, "Done.")]
        again = {**turn("user", TS, "Book the table for four", shown="Book the table for four"),
                 "went_on": {"said": "", "began": TS}}
        chat["turns"] = [*other, again]
        self.assertEqual(self.said(chat)[-1]["content"], "Book the table for four")
        self.assertEqual(web_chat._went_on(chat), (set(), {}))
        self.assertEqual(web_chat.message_began(chat), TS)

    def test_only_what_is_prepared_says_the_operator_went_on_before_they_did(self):
        chat = self.paused("Book the table", "")
        chat["turns"].pop()
        self.assertNotIn("had not finished", web_chat.dialogue(chat)[-1][2])        # read_thread
        self.assertIn("had not finished", self.said(chat, voiced=True)[-1]["content"])

    def test_a_draft_made_since_the_first_piece_is_of_the_same_message(self):
        """Bug guarded (pre-gate review): "write hi to Ann", then "in Italian", let the draft go that nobody had seen."""
        self.assertEqual(web_chat.message_began(self.paused("Write hi to Ann", "in Italian", "please do")), TS)
        # "ok" over an answer of which nothing was heard is no piece of the message, and confirms nothing of it either.
        self.assertEqual(web_chat.message_began(self.paused("Write hi to Ann", "ok")), TS)
        self.assertEqual(web_chat.message_began(self.paused("Write hi to Ann", "in Italian", "thanks")), TS)
        self.assertEqual(web_chat.message_began(self.paused("Write hi to Ann", "ok", heard="I wrote it.")), "")
        self.assertEqual(web_chat.message_began(self.paused("Write hi to Ann", "ok", surface={"on": "iphone"})), "")

    def test_a_message_that_goes_on_after_a_pause_in_the_car_is_read_whole(self):
        chat = self.paused("Book the table", "for four", "on Friday")
        said = self.said(chat)
        self.assertEqual([m["content"] for m in said if m["role"] == "user"],
                         ["Book the table", "Book the table for four", "Book the table for four on Friday"])
        self.assertIn("had not finished", said[1]["content"])
        self.assertIn("nothing I know of", said[1]["content"])
        self.assertEqual([t["content"] for t in web_chat.load(CID)["turns"] if t["role"] == "user"],
                         ["Book the table", "for four", "on Friday"])          # kept as sent
        lines = [i["spoken"]["line"] for i in self.get(f"/app/v1/chat/wisp/{CID}")["items"] if i.get("spoken")]
        self.assertEqual(len(lines), 2)
        self.assertTrue(all("You went on speaking" in line for line in lines))

    def test_work_started_before_the_message_went_on_is_named_and_not_done_twice(self):
        calls = ["⚙ send_message {\"text\": \"Hi\"}", "✓ send_message", "⚙ remind {}"]
        cut = self.said(self.paused("Write to Ann", "and to Bo", activity=calls))[1]["content"]
        self.assertIn("Started by then: send_message (returned); remind (no result seen).", cut)
        self.assertIn(web_chat.WENT_ON_WORK, cut)
        # The answer may have ended just before the operator spoke: written, its work done, and not a word of it heard.
        cut = self.said(self.paused("Write to Ann", "and to Bo", activity=calls, content="Sent.", note="",
                                    note_kind=None))[1]["content"]
        self.assertIn("Called in it: send_message (returned); remind (no result seen). A call that only put a card before the "
                      "operator has done nothing yet.", cut)
        self.assertIn(web_chat.WENT_ON_WORK, cut)

    def test_only_an_unheard_answer_talked_over_in_the_car_joins_what_was_said(self):
        for case in ({"heard": "Yes."}, {"why": "stop"}, {"why": "end"}, {"why": "sound"}, {"surface": {"on": "iphone"}},
                     {"note": "error: x", "note_kind": "model"}):
            with self.subTest(**case):
                said = self.said(self.paused("Book the table", "for four", **case))
                self.assertEqual(said[-1]["content"], "for four")
                self.assertNotIn("had not finished", said[1]["content"])
        chat = self.paused("Book the table", "for four")
        for change in ({"via": None}, {"surface": {"on": "iphone"}}, {"page": {"slug": "a", "title": "A"}}):
            with self.subTest(**change):
                before = {**chat, "turns": chat["turns"][:-1]}
                self.assertTrue(web_chat._goes_on(before, chat["turns"][-1]))
                self.assertFalse(web_chat._goes_on(before, {**chat["turns"][-1], **change}))

    def test_what_was_attached_to_the_rest_of_a_message_stays(self):
        chat = self.paused("Look at", "this one")
        chat["turns"][-1]["content"] = "[screen]\n\nthis one\n\n- photo.png"
        self.assertEqual(self.said(chat)[-1]["content"], "[screen]\n\nLook at this one\n\n- photo.png")
        chat["turns"][-1].update(content="[this one is open]\n\nthis one")      # the same words before his
        self.assertEqual(self.said(chat)[-1]["content"], "[this one is open]\n\nLook at this one")

    def test_a_message_that_goes_on_never_reaches_back_over_a_clear(self):
        chat = self.paused("Book the table", "for four")
        rest = chat["turns"].pop()
        self.assertTrue(web_chat._goes_on(chat, rest))
        chat["clears"] = [{"at": TS, "turn": 2}]
        self.assertFalse(web_chat._goes_on(chat, rest))
        del rest["went_on"]
        chat["turns"].append(rest)
        self.assertEqual(self.said(chat)[-1]["content"], "for four")
        whole = web_chat.dialogue(chat)                                  # read_thread reads past the clear
        self.assertEqual(whole[-1][2], "for four")
        self.assertNotIn("had not finished", whole[1][2])

    def test_messages_queued_from_two_screens_are_not_taken_for_one_said_in_the_car(self):
        chat = self.paused("Book the table", "")
        queued = [turn("user", TS, words, shown=words, via="voice", surface=on, mid=words)
                  for words, on in (("from the phone", {"on": "iphone"}), ("for four", self.CAR))]
        chat["turns"].pop()
        chat["queued"] = queued
        self.assertTrue(web_chat._flush_queue(chat))
        self.assertEqual(self.said(chat)[-1]["content"], "from the phone\n\nfor four")

    def test_the_feed_says_nothing_of_a_message_that_has_not_gone_on_yet(self):
        chat = self.paused("Book the table", "for four", "on Friday")
        chat["turns"].pop()
        web_chat.save(chat)
        lines = [i["spoken"]["line"] for i in self.get(f"/app/v1/chat/wisp/{CID}")["items"] if i.get("spoken")]
        self.assertIn("You went on speaking", lines[0])
        self.assertEqual(lines[1], "Interrupted before any of it was heard aloud")

    def test_what_is_prepared_while_the_operator_goes_on_is_the_whole_message(self):
        """Prepared for the last words alone, memory was searched for them and then again for the whole."""
        chat = self.paused("Book the table", "for four")
        del chat["turns"][-1]
        with mock.patch.object(web_chat, "_post", return_value=(200, {})) as post:
            web_chat.warm_voice(chat, "for four")
        body = post.call_args.args[2]
        self.assertEqual(body["text"], "Book the table for four")
        cleared = {**chat, "clears": [{"turn": len(chat["turns"])}]}         # cleared, and these are its first words
        self.assertEqual(web_chat._may_go_on(cleared), {})
        with mock.patch.object(web_chat, "_post", return_value=(200, {})) as post:
            web_chat.warm_voice(chat, "no")
        self.assertEqual(post.call_args.args[2]["text"], "no")
        chat["turns"].append({**turn("user", TS, "for four", shown="for four", via="voice", surface=self.CAR),
                              "went_on": {"said": "Book the table", "began": TS}})
        said = self.said(chat)
        self.assertEqual(said[-1]["content"], body["text"])
        self.assertEqual(said[:-1], body["history"])               # the prepared session can go on

    def test_position_validation_and_missing_reply(self):
        self.saved("Answer.")
        for bad in ({"why": "bad"}, {"heard": 4}, {"before": "x" * 100001}, {"cut": None}):
            self.error(self.api(POSITION, "POST", report(**bad)), 400, "bad_request")
        self.error(self.api(POSITION, "POST", report(reply="other")), 404, "not_found")
        self.error(self.api(POSITION, "POST", report(cid="web-missing")), 404, "not_found")

    def test_surrogate_position_is_refused_before_it_can_reach_finish(self):
        relay = self.running()
        self.error(self.api(POSITION, "POST", report(reply=relay.id, heard="\ud800")), 400, "bad_request")
        self.assertIsNone(relay.position)
        web_chat._finish(relay, "Answer.", [], None, None)
        self.assertEqual(web_chat.load(CID)["state"], "idle")

    def test_log_checks_chat_and_utf8_and_appends_without_reading_small_file(self):
        self.chat([], kind="from")
        rows = [{"kind": "add", "heard": "words"}]
        for cid in ("web-missing", "web-" + "x" * 2000):
            self.error(self.api(AUDIO_LOG, "POST", {"cid": cid, "rows": rows}), 404, "not_found")
        self.chat([], cid="web-other", **{"instance": "example"})
        self.error(self.api(AUDIO_LOG, "POST", {"cid": "web-other", "rows": rows}), 404, "not_found")
        self.error(self.api(AUDIO_LOG, "POST", {"cid": CID, "rows": [{"kind": "add", "heard": "\ud800"}]}),
                   400, "bad_request")
        path = self.sup / web_chat.VOICE_AUDIO
        opened = type(path).open
        def append_only(file, mode="r", *args, **kwargs):
            if file == path:
                self.assertEqual(mode, "a")
            return opened(file, mode, *args, **kwargs)
        with mock.patch.object(type(path), "open", append_only):
            self.get(AUDIO_LOG, method="POST", data={"cid": "from", "rows": rows})
        self.assertEqual(json.loads(path.read_text())["chat"], CID)

    def test_mixed_queue_keeps_modality_of_its_last_message_but_retains_remainder(self):
        for first in ({}, {"via": "voice"}):
            with self.subTest(first=first):
                chat = self.interrupted()
                chat["queued"] = [turn("user", TS, "First", **first), turn("user", TS, "Second", via="voice")]
                self.assertTrue(web_chat._flush_queue(chat))
                self.assertTrue(web_chat.spoken(chat))
                self.assertIs(chat["turns"][-1].get("all_spoken", True), bool(first))
                self.assertEqual("Two." in self.said(chat)[1]["content"], not first)

    def test_invalid_spoken_is_ignored_in_feed_request_and_digest(self):
        valid = {"text": "One.", "chars": 4, "why": "speech", "exact": True}
        invalid = [None, {}, {**valid, "why": "other"}, {**valid, "chars": -1},
                   {**valid, "chars": 100}, {**valid, "chars": True},
                   {k: v for k, v in valid.items() if k != "chars"},
                   {k: v for k, v in valid.items() if k != "exact"}]
        other = self.chat([turn("user", TS, "Other question")], cid="web-other")
        for position in invalid:
            with self.subTest(position=position):
                chat = self.saved("One. Two.", spoken=position)
                item = self.get(f"/app/v1/chat/wisp/{CID}")["items"][-1]
                self.assertNotIn("spoken", item)
                self.assertEqual(self.said(chat)[-1]["content"], "One. Two.")
                self.assertIn("me: One. Two.", web_chat._api_messages(other)[0]["content"])

    def test_heard_code_or_table_is_only_announced(self):
        for markdown in ("```python\nprint(1)\n```", "| A | B |\n| --- | --- |\n| 1 | 2 |"):
            with self.subTest(markdown=markdown):
                self.saved(markdown + "\n\nMore.")
                self.position(heard=markdown)
                text = web_chat._api_messages(web_chat.load(CID))[-1]["content"]
                self.assertEqual(text.count("Code blocks and tables were only announced aloud, not read."), 1)

    def test_sound_break_is_marked_and_rewarms(self):
        self.saved("One two. More.")
        posted = threading.Event()
        with mock.patch.object(web_chat, "_post", side_effect=lambda *a, **k: (posted.set(), (200, {}))[1]) as post:
            self.position(cut="One two.", cut_heard="One", why="sound")
            self.assertTrue(posted.wait(2))
        text = post.call_args.args[2]["history"][-1]["content"]
        self.assertIn("[The sound broke off here: nothing after this was heard. The last words are an estimate.", text)
        self.assertIn("read_thread shows it.", text)
        self.assertNotIn("More.", text)
        item = self.get(f"/app/v1/chat/wisp/{CID}")["items"][-1]
        self.assertEqual(item["spoken"]["line"], "The sound broke off after “…One”")

    def test_over_before_position_worker_runs_drops_the_old_warm(self):
        self.saved("One. Two.")
        (self.inst / "wisp/config.env").write_text("VOICE_MODE=on\n")
        with mock.patch.object(web_chat.threading, "Thread") as thread, mock.patch.object(web_chat, "warm_voice") as warm:
            self.position(heard="One.", why="speech")
            position_worker = thread.call_args.kwargs
            self.assertEqual(self.api("/app/v1/chat/wisp/voice/warm", "POST", {"cid": CID, "over": True}).status, 202)
            over_worker = thread.call_args.kwargs
            for worker in (over_worker, position_worker):
                worker["target"](*worker["args"], **worker.get("kwargs", {}))
            warm.assert_called_once()
            self.assertEqual(warm.call_args.args[1:], ("", True))

    def test_over_while_the_warm_up_is_prepared_drops_it(self):
        """Nothing waits for a warm-up (its request may take two minutes): it is looked at again just before it is sent."""
        chat = self.saved("One. Two.")
        prepared = web_chat._api_messages

        def closed_meanwhile(*args, **kwargs):
            web_chat._warm_requests[CID] = (object(), True)
            return prepared(*args, **kwargs)
        with mock.patch.object(web_chat, "_api_messages", side_effect=closed_meanwhile), \
                mock.patch.object(web_chat, "_post") as post:
            web_chat._run_voice_warm(chat, web_chat._warm_requests.get(CID), turn_index=1)
            post.assert_not_called()

    def test_over_while_reply_runs_stales_its_position(self):
        relay = self.running()
        with mock.patch.object(web_chat.threading, "Thread") as thread:
            self.position(reply=relay.id, heard="One.", why="speech")
            web_chat.schedule_voice_warm(web_chat.load(CID), "", True)
            thread.reset_mock()
            web_chat._finish(relay, "One. Two.", [], None, None)
            worker = thread.call_args.kwargs
        with mock.patch.object(web_chat, "warm_voice") as warm:
            worker["target"](*worker["args"], **worker.get("kwargs", {}))
            warm.assert_not_called()

    def test_cleared_or_retried_position_does_not_schedule_warm(self):
        for cleared in (False, True):
            with self.subTest(cleared=cleared):
                chat = self.saved("One. Two.", retried=not cleared)
                if cleared:
                    chat["clears"] = [{"at": TS, "turn": 2}]
                    web_chat.save(chat)
                with mock.patch.object(web_chat.threading, "Thread") as thread:
                    self.position(heard="One.", why="speech")
                    thread.assert_not_called()

    def test_clear_or_retry_after_scheduling_drops_the_warm(self):
        for cleared in (False, True):
            with self.subTest(cleared=cleared):
                self.saved("One. Two.")
                with mock.patch.object(web_chat.threading, "Thread") as thread:
                    self.position(heard="One.", why="speech")
                worker = thread.call_args.kwargs
                chat = web_chat.load(CID)
                if cleared:
                    chat["clears"] = [{"at": TS, "turn": 2}]
                else:
                    chat["turns"][-1]["retried"] = True
                web_chat.save(chat)
                with mock.patch.object(web_chat, "warm_voice") as warm:
                    worker["target"](*worker["args"], **worker.get("kwargs", {}))
                    warm.assert_not_called()

    def test_end_or_clear_invalidates_a_delayed_position_worker(self):
        for action in ("end", "clear"):
            with self.subTest(action=action):
                self.saved("One. Two.")
                with mock.patch.object(web_chat.threading, "Thread") as thread:
                    self.position(heard="One.", why="speech")
                worker = thread.call_args.kwargs
                with mock.patch.object(web_chat, "_post", return_value=(202, {})):
                    if action == "end":
                        web_chat.end(CID)
                        web_chat.reopen("wisp", CID)
                    else:
                        web_chat.clear("wisp", CID)
                with mock.patch.object(web_chat, "warm_voice") as warm:
                    worker["target"](*worker["args"], **worker.get("kwargs", {}))
                    warm.assert_not_called()

    def test_log_filters_rows_and_keeps_only_the_last_5000(self):
        self.saved("Answer.")
        path = self.sup / web_chat.VOICE_AUDIO
        path.write_text("".join(json.dumps({"at_s": k, "heard": "x" * 300, "state": "x" * 300,
                                            "route": "x" * 300}) + "\n" for k in range(5000)))
        rows = [{"kind": "echo", "heard": "x" * 400, "lag_s": 0.4, "playing": True, "extra": "discard", "ts": "fake"},
                {"kind": "stop", "at_s": 5001}]
        self.assertEqual(self.get(AUDIO_LOG, method="POST", data={"cid": CID, "rows": rows}), {"kept": 2})
        kept = list(map(json.loads, path.read_text().splitlines()))
        self.assertEqual(len(kept), 5000)
        self.assertEqual(kept[0]["at_s"], 2)
        self.assertEqual({k: v for k, v in kept[-2].items() if k != "ts"},
                         {"instance": "wisp", "chat": CID, "kind": "echo", "heard": "x" * 300, "playing": True, "lag_s": 0.4})
        self.assertNotEqual(kept[-2]["ts"], "fake")
        self.assertEqual(kept[-1]["at_s"], 5001)
        self.assertNotIn("x" * 300, str(web_chat.log.call_args_list))
        for bad in ([{}], [{"kind": "no"}], [{"kind": "add", "level_db": float("inf")}],
                    [{"kind": "add", "lag_s": float("nan")}], [{"kind": "add"}] * 51, ["add"]):
            self.error(self.api(AUDIO_LOG, "POST", {"cid": CID, "rows": bad}), 400, "bad_request")
        self.assertEqual(list(map(json.loads, path.read_text().splitlines())), kept)


    def test_a_noise_that_paused_the_speech_is_kept_with_how_long_it_waited(self):
        """Issue 543: a cough holds the speech and lets it go on; the record says how long that took."""
        self.saved("Answer.")
        row = {"kind": "resume", "state": "speaking", "heard": "Ehm", "held_s": 0.7, "confidence": 0.4,
               "sound": "cough", "sound_sure": 0.93, "decided": "sound"}
        self.assertEqual(self.get(AUDIO_LOG, method="POST", data={"cid": CID, "rows": [row]}), {"kept": 1})
        kept = json.loads((self.sup / web_chat.VOICE_AUDIO).read_text())
        self.assertEqual({k: kept[k] for k in row}, row)

    def test_the_audio_s_state_is_kept_with_a_row_and_on_its_own(self):
        self.chat([], kind="from")
        state = {"app": "9.9.9 (9)", "cancelling": True, "agc": False, "mode": "voice", "mic_mode": "standard", "restarts": 1,
                 "repairs": 0, "playing_s": 2.5, "resumed_s": None, "echo_share": 0.4, "echo_db": -30.5, "echo_lag_s": 0.1,
                 "play_db": -20.0}
        rows = [{"kind": "echo", "words": 1, "matched": 1, **state},
                {"kind": "audio", "why": "trial", "looks": 20, "echo_max": 0.6, "step": "normal", "words": 3, "matched": 2,
                 "of": 30, "waited": False, **state}]
        self.assertEqual(self.get(AUDIO_LOG, method="POST", data={"cid": "from", "rows": rows}), {"kept": 2})
        kept = [json.loads(line) for line in (self.sup / web_chat.VOICE_AUDIO).read_text().splitlines()]
        self.assertEqual([{k: v for k, v in row.items() if k not in ("ts", "instance", "chat")} for row in kept], rows)
        # The log is not the conversation: nothing in it reaches the instance.
        self.assertEqual(web_chat.load(CID)["turns"], [])
        self.assertNotIn("9.9.9", json.dumps(web_chat._api_messages(web_chat.load(CID))))

    def test_an_audio_row_keeps_no_words(self):
        self.chat([], kind="from")
        row = {"kind": "audio", "why": "spoken", "heard": "a made-up phrase", "playing": "another one", "sound": "cough",
               "words": "three made-up words", "clicks": False, "route": "Speaker"}
        self.get(AUDIO_LOG, method="POST", data={"cid": "from", "rows": [row, {**row, "kind": "echo"}]})
        audio, echo = [json.loads(line) for line in (self.sup / web_chat.VOICE_AUDIO).read_text().splitlines()]
        self.assertEqual({k: v for k, v in audio.items() if k not in ("ts", "instance", "chat")},
                         {"kind": "audio", "why": "spoken", "clicks": False, "route": "Speaker"})
        self.assertEqual(echo["heard"], "a made-up phrase")

    def test_the_echo_check_of_an_instance_never_written_to_is_kept_and_makes_no_chat(self):
        rows = [{"kind": "audio", "why": "trial", "words": 3}]
        self.assertEqual(self.get(AUDIO_LOG, method="POST", data={"cid": "from", "rows": rows}), {"kept": 1})
        kept = json.loads((self.sup / web_chat.VOICE_AUDIO).read_text())
        self.assertEqual((kept["chat"], kept["why"]), ("from", "trial"))
        self.assertIsNone(web_chat.from_chat(kept["instance"], create=False))


class VoicePositionStreamTest(VoiceTest):
    def test_running_stream_report_precedes_stop(self):
        hold = threading.Event()
        self.fake.script = voice_turn(hold)
        self.fake.warm_hold.set()
        cid = self.sent(self.send(text="weather?", mid="v-1", voice="1"))
        relay = web_chat.stream_of(cid)
        self.wait_for(lambda: any(e["type"] == "draft" for e in relay.events), what="the first draft")
        self.assertEqual(self.get(POSITION, method="POST", data=report(cid, relay.id, heard="Let me ", why="stop")),
                         {"kept": True})
        self.get("/app/v1/chat/wisp/stop", method="POST", data={"cid": cid})
        answer = self.wait_idle(cid)["turns"][-1]
        self.assertEqual(answer["content"], "Let me ")
        self.assertEqual(answer["spoken"]["text"], "Let me ")

    def test_position_after_stream_end_warms_the_shortened_history(self):
        self.fake.script = voice_turn()
        self.fake.warm_hold.set()
        cid = self.sent(self.send(text="weather?", mid="v-1", voice="1"))
        self.wait_idle(cid)
        reply = web_chat.stream_of(cid).id
        self.assertEqual(self.get(POSITION, method="POST", data=report(cid, reply, before="Let me look.", why="speech")), {"kept": True})
        self.wait_for(lambda: self.fake.bodies("/v1/chat/warm"), what="the updated warm request")
        warm, = self.fake.bodies("/v1/chat/warm")
        self.assertIs(warm["changed"], True)
        self.assertNotIn("It is sunny.", json.dumps(warm))
        self.assertIn("Let me look.", json.dumps(warm))
        self.sent(self.send(text="again?", mid="v-2", voice="1"))
        self.wait_idle(cid)
        self.assertNotIn("It is sunny.", json.dumps(self.fake.bodies()[-1]))


class ChangedWarmRunnerTest(WarmFixture, unittest.TestCase):
    def test_changed_history_reaches_the_already_running_process(self):
        session = self.warm()
        warm = {"type": "warm", "messages": []}
        self.assertIsNone(session.reply(warm, lambda ev: None))
        self.assertEqual(session.reply(warm, lambda ev: None), runner.Warm.ALREADY)
        updated = {**warm, "changed": True, "messages": [{"role": "assistant", "content": "Heard words."}]}
        self.assertIsNone(session.reply(updated, lambda ev: None))
        requests = list(map(json.loads, (self.root / ".tmp/requests.jsonl").read_text().splitlines()))
        self.assertEqual(requests, [{**warm, "request": 1}, {**updated, "request": 2}])
        self.assertEqual(len(self.launched), 1)
