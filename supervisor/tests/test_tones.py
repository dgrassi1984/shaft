"""The tone of a spoken sentence (tones.py): its mark never reaches the chat, the stream or the voice, and the sentence
it began is said in that tone, whichever app asks for it."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest import mock

from supervisor import speech, tones, voices, web_chat
from supervisor.tests import test_speech, test_voice_stream as stream_fixtures
from supervisor.tests.test_speech import POCKET, FakeZonosHTTP
from supervisor.tests.test_voice_stream import DONE, chunk, event

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "template"))
from shaft import prompts, talk   # noqa: E402

GIOVANNI = "server:zonos:giovanni"
MARKED = "[tone: happy] Ce l'abbiamo fatta! Il resto è come ieri. [tone: sorry] Però il disco è pieno."
CLEAN = "Ce l'abbiamo fatta! Il resto è come ieri. Però il disco è pieno."


class ReaderTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch.object(tones, "_texts", {}))

    def test_every_cut_of_the_stream_gives_the_same_clean_text(self):
        """Bug guarded: a mark cut between two pieces reaches the app, which says "tone happy" aloud."""
        for size in range(1, len(MARKED) + 1):
            reader = tones.Reader("wisp")
            pieces = [reader.feed(MARKED[i:i + size]) for i in range(0, len(MARKED), size)] + [reader.finish()]
            self.assertEqual("".join(pieces), CLEAN, size)
            self.assertFalse([p for p in pieces if "[" in p], size)
            self.assertEqual(tones.of("wisp", "Ce l'abbiamo fatta!"), "happy", size)
            self.assertEqual(tones.of("wisp", "Però il disco è pieno."), "sorry", size)

    def test_what_is_no_mark_is_kept(self):
        for text in ("See [the notes](https://example.com) and [1].", "An open [", "[to", "[done] Fatto.", "a [tone] of"):
            self.assertEqual(tones.strip(text), text)
        self.assertEqual(tones.strip("Fatto. [tone: hap"), "Fatto. ")      # a reply stopped inside a mark

    def test_an_unknown_tone_is_taken_out_and_neutral_and_an_italian_one_understood(self):
        reader = tones.Reader("wisp")
        self.assertEqual(reader.feed("[tone: angry] Uno due. [Tono: Perplesso] Tre quattro."), "Uno due. Tre quattro.")
        self.assertIsNone(tones.of("wisp", "Uno due."))
        self.assertEqual(tones.of("wisp", "Tre quattro."), "puzzled")

    def test_a_tone_covers_its_own_sentence_only(self):
        tones.Reader("wisp").feed(MARKED)
        for other in ("Il resto è come ieri.", "Fatto.", "Ce", "Ce l'abbiamo", "", "…"):
            self.assertIsNone(tones.of("wisp", other), other)
        self.assertIsNone(tones.of("other", "Ce l'abbiamo fatta!"))

    def test_the_sentence_is_found_as_the_app_renders_it(self):
        tones.Reader("wisp").feed("[tone: calm] **Il sig. Rossi** arriva alle [nove](https://example.com). Poi vediamo.")
        self.assertEqual(tones.of("wisp", "Il sig. Rossi arriva alle nove."), "calm")
        tones.Reader("wisp").feed("[tone: happy] [voice] Fatto.")
        self.assertEqual(tones.of("wisp", "Fatto."), "happy")

    def test_a_sentence_later_said_plainly_is_neutral(self):
        """Bug guarded: "Yes." said happily once made every plain "Yes." of the next hour happy, and so did another
        sentence with the same first words (Codex review)."""
        tones.Reader("wisp").feed("[tone: happy] Yes. [tone: happy] I can see the sun.")
        tones.Reader("wisp").feed("Yes. I can see the problem.")
        self.assertIsNone(tones.of("wisp", "Yes."))
        self.assertIsNone(tones.of("wisp", "I can see the problem."))
        self.assertEqual(tones.of("wisp", "I can see the sun."), "happy")

    def test_a_sentence_that_starts_with_a_link_and_a_long_text(self):
        tones.Reader("wisp").feed("[tone: happy] [The report](https://example.com/a) works.")
        self.assertEqual(tones.of("wisp", "The report works."), "happy")
        tones.Reader("wisp").feed("[tone: calm] Fine. " + "a " * 100_000)
        self.assertEqual(tones.of("wisp", "Fine."), "calm")
        self.assertLessEqual(sum(len(p[1]) for p in tones._texts["wisp"][-1][1]), tones.KEPT_CHARS)

    def test_the_last_tone_of_a_repeated_sentence_wins_and_an_old_one_is_forgotten(self):
        tones.Reader("wisp").feed("[tone: happy] Fatto. ")
        tones.Reader("wisp").feed("[tone: calm] Fatto. ")
        self.assertEqual(tones.of("wisp", "Fatto."), "calm")
        with mock.patch.object(tones, "KEPT_S", -1):
            self.assertIsNone(tones.of("wisp", "Fatto."))

    def test_every_tone_has_a_sound_a_mark_and_the_templates_own_strip(self):
        self.assertEqual(set(speech.ZONOS_TONES), set(tones.TONES))
        for tone in tones.TONES:
            self.assertIn(f"[tone: {tone}]", prompts.TONE_NOTE)
        self.assertEqual(talk.TONE_MARK.sub("", MARKED), CLEAN)


class SpeechToneTest(test_speech.SpeechTest):
    """The speech route, with the fake engines of test_speech (whose own tests are not run again)."""

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(tones, "_texts", {}))
        self.enable("pocket", "zonos")
        root = self.root / "zonos"
        (root / "gguf" / "voices").mkdir(parents=True)
        (root / "gguf" / "steer.gguf").touch()
        self.enterContext(mock.patch.object(speech, "ZONOS", root))
        self.fake = FakeZonosHTTP()
        self.fake.release.set()
        self.enterContext(mock.patch.object(self.zonos, "_connect", self.fake.connect))
        self.enterContext(mock.patch.object(speech, "speaker_ids", return_value={"giovanni": "g", "rupert": "r"}))
        tones.Reader("example").feed(MARKED)

    def said(self, text, voice=GIOVANNI):
        response = self.post(text, voice)
        self.assertEqual(response.status, 200, response.body)
        self.assertTrue(b"".join(response.stream))
        return self.fake.body.get("controls") if voice != POCKET else None

    def test_a_marked_sentence_is_said_in_its_tone_and_the_others_plainly(self):
        voices.assign("example", "it", GIOVANNI, "operator")
        self.assertEqual(self.said("Ce l'abbiamo fatta!"), speech.ZONOS_TONES["happy"])
        self.assertIsNone(self.said("Il resto è come ieri."))
        self.assertEqual(self.said("Però il disco è pieno."), speech.ZONOS_TONES["sorry"])
        voices.set_emotion("example", False)
        self.assertIsNone(self.said("Ce l'abbiamo fatta!"))

    def test_another_instances_voice_or_an_engine_without_tones_stays_neutral(self):
        voices.assign("other", "it", GIOVANNI, "operator")
        self.assertIsNone(self.said("Ce l'abbiamo fatta!"))
        voices.assign("example", "it", POCKET, "operator")
        self.said("Ce l'abbiamo fatta!", POCKET)
        self.assertFalse(voices.tones_wanted("example"))

    def test_an_install_without_the_steering_file_speaks_neutrally(self):
        (speech.ZONOS / "gguf" / "steer.gguf").unlink()
        voices.assign("example", "it", GIOVANNI, "operator")
        self.assertIsNone(self.said("Ce l'abbiamo fatta!"))
        self.assertEqual(voices.emotion("example"), {"on": True, "available": False})

    def test_an_engine_switched_off_offers_no_tones(self):
        voices.assign("example", "it", GIOVANNI, "operator")
        self.assertTrue(voices.tones_wanted("example"))
        self.enable("pocket")
        self.assertFalse(voices.tones_wanted("example"))

    def test_our_voices_are_added_when_the_engine_starts(self):
        self.said("Ciao.")
        self.assertEqual(sorted(p.name for p in (speech.ZONOS / "gguf" / "voices" / "Italian").iterdir()),
                         ["Giovanni_it_M_1.codes.npy", "Giovanni_it_M_1.embedding.npy", "Giovanni_it_M_1.mp3"])

    def test_the_switch_and_the_marked_voices_are_in_the_voices_object(self):
        voices.assign("example", "it", GIOVANNI, "operator")
        got = json.loads(self.post(path="/voices/example", body={"emotion": False}).body)
        self.assertEqual(got["emotion"], {"on": False, "available": True})
        self.assertEqual({r["identifier"].split(":")[1] for r in got["available"]["server"] if r.get("emotion")}, {"zonos"})
        self.errors(self.post(path="/voices/example", body={"emotion": "no"}), 400, "bad_request")
        self.assertEqual(voices.change_self_setting("example", "voice_emotion", "on")["before"], "off")
        self.assertTrue(voices.tones_wanted("example"))
        with self.assertRaises(voices.Refused):
            voices.change_self_setting("example", "voice_emotion", "maybe")


for _name in [n for n in dir(test_speech.SpeechTest) if n.startswith("test_")]:
    setattr(SpeechToneTest, _name, None)


class RelayToneTest(stream_fixtures.VoiceTest):
    """A spoken reply through the real relay."""

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(tones, "_texts", {}))
        self.wanted = self.enterContext(mock.patch.object(voices, "tones_wanted", return_value=True))
        pieces = [MARKED[i:i + 5] for i in range(0, len(MARKED), 5)]
        self.fake.script = [event("draft", text="[tone: calm] Guardo."), event("step_end", answer=False),
                            chunk({"reasoning_content": "[tone: calm] Guardo.\n"}),
                            event("said", text="[tone: calm] Guardo."),
                            *(event("draft", text=p) for p in pieces), event("step_end", answer=True),
                            chunk({"content": MARKED}), chunk({}, "stop", interjections_heard=0), DONE]

    def reply(self):
        cid = self.sent(self.send(text="Com'è andata?", mid="v-1", voice="1"))
        return self.wait_idle(cid), web_chat.stream_of(cid).events

    def test_no_mark_is_streamed_shown_or_saved_and_the_next_spoken_request_has_it(self):
        chat, events = self.reply()
        self.assertNotIn("tone", json.dumps(events))
        self.assertEqual("".join(e["text"] for e in events if e["type"] == "draft"), "Guardo." + CLEAN)
        answer = chat["turns"][-1]
        self.assertEqual(answer["content"], CLEAN)
        self.assertNotIn("tone", json.dumps(answer["activity"]))
        self.assertNotIn("tone:", json.dumps(web_chat.build("wisp", chat, [])))
        self.assertEqual(tones.of("wisp", "Guardo."), "calm")
        self.assertEqual(tones.of("wisp", "Però il disco è pieno."), "sorry")
        self.assertIs(self.fake.bodies()[-1]["tones"], True)
        self.assertEqual(web_chat._api_messages(chat, voiced=True)[-1]["content"], MARKED)   # the model's session goes on
        self.assertEqual(web_chat._api_messages(chat, voiced=False)[-1]["content"], CLEAN)   # a typed reply copies none

    def test_a_voice_without_tones_is_not_offered_them(self):
        self.wanted.return_value = False
        self.reply()
        self.assertNotIn("tones", self.fake.bodies()[-1])


if __name__ == "__main__":
    unittest.main()
