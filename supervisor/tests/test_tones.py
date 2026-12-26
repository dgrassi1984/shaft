"""The tone of a spoken sentence (tones.py): its mark never reaches the chat, the stream or the voice, and the sentence
it began is said in that tone, whichever app asks for it."""
from __future__ import annotations

import json
import sys
import time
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
            self.assertEqual(tones.of("wisp", "Ce l'abbiamo fatta!").tone, "happy", size)
            self.assertEqual(tones.of("wisp", "Però il disco è pieno.").tone, "sorry", size)

    def test_what_is_no_mark_is_kept(self):
        for text in ("See [the notes](https://example.com) and [1].", "An open [", "[to", "[done] Fatto.", "a [tone] of"):
            self.assertEqual(tones.strip(text), text)
        self.assertEqual(tones.strip("Fatto. [tone: hap"), "Fatto. ")      # a reply stopped inside a mark

    def test_an_unknown_tone_is_taken_out_and_neutral_and_an_italian_one_understood(self):
        reader = tones.Reader("wisp")
        self.assertEqual(reader.feed("[tone: angry] Uno due. [Tono: Perplesso] Tre quattro."), "Uno due. Tre quattro.")
        self.assertIsNone(tones.of("wisp", "Uno due.").tone)
        self.assertEqual(tones.of("wisp", "Tre quattro.").tone, "puzzled")

    def test_a_tone_covers_its_own_sentence_only(self):
        tones.Reader("wisp").feed(MARKED)
        for other in ("Il resto è come ieri.", "Fatto.", "Ce", "Ce l'abbiamo", "", "…"):
            self.assertIsNone(tones.of("wisp", other).tone, other)
        self.assertIsNone(tones.of("other", "Ce l'abbiamo fatta!").tone)

    def test_the_sentence_is_found_as_the_app_renders_it(self):
        tones.Reader("wisp").feed("[tone: calm] **Il sig. Rossi** arriva alle [nove](https://example.com). Poi vediamo.")
        self.assertEqual(tones.of("wisp", "Il sig. Rossi arriva alle nove.").tone, "calm")
        tones.Reader("wisp").feed("[tone: happy] [voice] Fatto.")
        self.assertEqual(tones.of("wisp", "Fatto.").tone, "happy")

    def test_a_sentence_later_said_plainly_is_neutral(self):
        """Bug guarded: "Yes." said happily once made every plain "Yes." of the next hour happy, and so did another
        sentence with the same first words (Codex review)."""
        tones.Reader("wisp").feed("[tone: happy] Yes. [tone: happy] I can see the sun.")
        tones.Reader("wisp").feed("Yes. I can see the problem.")
        self.assertIsNone(tones.of("wisp", "Yes.").tone)
        self.assertIsNone(tones.of("wisp", "I can see the problem.").tone)
        self.assertEqual(tones.of("wisp", "I can see the sun.").tone, "happy")

    def test_a_sentence_that_starts_with_a_link_and_a_long_text(self):
        tones.Reader("wisp").feed("[tone: happy] [The report](https://example.com/a) works.")
        self.assertEqual(tones.of("wisp", "The report works.").tone, "happy")
        tones.Reader("wisp").feed("[tone: calm] Fine. " + "a " * 100_000)
        self.assertEqual(tones.of("wisp", "Fine.").tone, "calm")
        self.assertLessEqual(sum(len(p[1]) for p in tones._texts["wisp"][-1][1]), tones.KEPT_CHARS)

    def test_the_last_tone_of_a_repeated_sentence_wins_and_an_old_one_is_forgotten(self):
        tones.Reader("wisp").feed("[tone: happy] Fatto. ")
        tones.Reader("wisp").feed("[tone: calm] Fatto. ")
        self.assertEqual(tones.of("wisp", "Fatto.").tone, "calm")
        with mock.patch.object(tones, "KEPT_S", -1):
            self.assertIsNone(tones.of("wisp", "Fatto.").tone)

    def test_every_tone_has_a_sound_a_mark_and_the_templates_own_strip(self):
        self.assertEqual(set(speech.ZONOS_TONES), {None, *tones.TONES})
        self.assertEqual(set(speech.ZONOS_STRONG), set(tones.TONES))
        for tone in tones.TONES:
            self.assertIn(f"[tone: {tone}]", prompts.TONE_NOTE)
        self.assertEqual(talk.TONE_MARK.sub("", MARKED), CLEAN)
        self.assertTrue(talk.LEANT.pattern.endswith(tones._LEAN.pattern))


class DeliveryTest(unittest.TestCase):
    """A strong tone, the word leant on, and the pause where the tone changes."""

    TEXT = ("[tone: warm strong] Ci siamo. Il conto è *già* chiuso, già da ieri. [tone: firm] Partiamo *domani*. "
            "[tone: firm] Alle nove. [tone: calm forte] Con calma.")

    def setUp(self):
        self.enterContext(mock.patch.object(tones, "_texts", {}))

    def test_every_cut_of_the_stream_takes_the_asterisks_out_and_keeps_how_each_sentence_is_said(self):
        clean = "Ci siamo. Il conto è già chiuso, già da ieri. Partiamo domani. Alle nove. Con calma."
        for size in range(1, len(self.TEXT) + 1):
            reader = tones.Reader("wisp")
            pieces = [reader.feed(self.TEXT[i:i + size]) for i in range(0, len(self.TEXT), size)] + [reader.finish()]
            self.assertEqual("".join(pieces), clean, size)
            self.assertFalse([p for p in pieces if "*" in p], size)
            for sentence, said in (("Ci siamo.", ("warm", True, None, False, False)),
                                   ("Il conto è già chiuso, già da ieri.", (None, False, ("già", 0), True, True)),
                                   ("Partiamo domani.", ("firm", False, ("domani", 0), True, True)),
                                   ("Alle nove.", ("firm", False, None, False, True)),
                                   ("Con calma.", ("calm", True, None, True, True))):
                self.assertEqual(tones.of("wisp", sentence), said, (size, sentence))

    def test_other_asterisks_are_kept_however_the_stream_is_cut(self):
        """Bugs guarded (Codex review): code lost its asterisks, and so did a product cut right before one."""
        for text, clean in (*((t, t) for t in (
                "**Fatto** e basta.", "* uno\n* due", "2*3*4", "2 *3* 4", "a * b * c", "a*b* + c", "`*x*`", "Usa `ls *report*`.",
                "``` \nls *report* \n``` ", "~~~\nls *x* \n~~~\n", "``ls *x*``", "a ~ *", "Fine *", "***tutto***", "*aperto e", "f(*args)")),
                ("Dico «*questo*», (*non altro*).", "Dico «questo», (non altro)."), ("`a` *poi* `*b*`", "`a` poi `*b*`"), ("e *a [b] ora* qui", "e a [b] ora qui"),
                ("un ` solo\ne *poi*", "un ` solo\ne poi")):
            for size in range(1, len(text) + 1):
                reader = tones.Reader()
                self.assertEqual("".join(reader.feed(text[i:i + size]) for i in range(0, len(text), size)) + reader.finish(),
                                 clean, (text, size))
            if "\ne *poi" not in text:
                self.assertEqual(talk.LEANT.sub(lambda m: m[1] or m[4], text), clean)
        self.assertEqual(tones.strip("[tone: calm] Un *corsivo*.", lean=False), "Un *corsivo*.")

    def test_the_second_of_two_equal_words_can_be_the_one_leant_on(self):
        text = "Prima no, e no è no."
        tones.Reader("wisp").feed("Prima no, e no è *no*.")
        said = tones.of("wisp", text)
        self.assertEqual(said.lean, ("no", 2))
        self.assertEqual(speech.lean_at(said, text), (17, 19))

    def test_a_sentence_of_its_own_is_found_before_the_same_words_in_another(self):
        tones.Reader("wisp").feed("Ho detto *no*. No.")
        self.assertIsNone(tones.of("wisp", "No.").lean)
        tones.Reader("wisp").feed("[tone: happy] Go. *Home* is ready. Go home.")
        self.assertEqual(tones.of("wisp", "Go home."), (None, False, None, False, True))

    def test_sentences_end_where_the_apps_end_them(self):
        tones.Reader("wisp").feed("[tone: happy] Il sig. Rossi arriva. Poi parto. [tone: warm] «Bene!» Allora vado.")
        self.assertEqual(tones.of("wisp", "Il sig. Rossi arriva.").tone, "happy")
        for sentence, tone in (("Poi parto.", None), ("«Bene!»", "warm"), ("Allora vado.", None)):
            said = tones.of("wisp", sentence)
            self.assertEqual((said.tone, said.turn), (tone, True), sentence)

        tones.Reader("wisp").feed("[tone: warm] Il titolo è “Sig.” prima del nome. Poi torno.")
        self.assertTrue(tones.of("wisp", "Poi torno.").turn)

    def test_a_long_text_is_searched_quickly(self):
        """Bug guarded (Codex review): 8 s for one sentence of a long reply, and each sentence is looked up."""
        tones.Reader("wisp").feed("*Go*. " * 4000)
        start = time.process_time()
        tones.of("wisp", "Missing.")
        self.assertLess(time.process_time() - start, 0.5)

    def test_a_delivery_tag_is_no_sentence(self):
        tones.Reader("wisp").feed("[voice] [tone: warm] Usa [note] per questo.")
        self.assertEqual(tones.of("wisp", "Usa [note] per questo.").tone, "warm")
        for text in ("[voice] [tone: warm] Ciao!", "[tone: warm] [voice] Ciao!"):
            tones.Reader("wisp").feed(text)
            self.assertEqual(tones.of("wisp", "Ciao!"), ("warm", False, None, False, False), text)

    def test_what_the_engine_is_asked(self):
        self.assertEqual(speech.steering(None, "Fatto."), {})
        self.assertEqual(speech.steering(tones.PLAIN, "Fatto."), {"controls": speech.ZONOS_TONES[None]})
        self.assertEqual(speech.steering(tones.Said("happy", True), "Fatto."), {"controls": speech.ZONOS_STRONG["happy"]})

    def test_the_word_leant_on_is_found_again_as_it_is_written_out_for_the_voice(self):
        """Bugs guarded (Codex review): a respelled word lost its emphasis, and a time written out took another's."""
        def leant(text, word, before=0):
            said = tones.Said(lean=(word, before))
            write = lambda t: speech.respell(speech.prepare(t), "zonos")
            spans = speech.steering(said, text, speech.lean_at(said, text), write).get("control_spans")
            return spans and write(text)[spans[0]["start"]:spans[0]["end"]]
        self.assertEqual(leant("Cambia il font.", "font"), "fònt")
        self.assertEqual(leant("Alle 9:30, nove minuti dopo.", "nove"), "nove")
        self.assertEqual(leant("Va bene così.", "bene"), "bene")
        self.assertEqual(leant("Ci vediamo 3 gen alle 9:30.", "alle"), "alle")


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
        self.assertEqual(self.said("Il resto è come ieri."), speech.ZONOS_TONES[None])
        self.assertEqual(self.said("Però il disco è pieno."), speech.ZONOS_TONES["sorry"])
        voices.set_emotion("example", False)
        self.assertIsNone(self.said("Ce l'abbiamo fatta!"))

    def test_a_pause_comes_before_a_sentence_in_another_tone_only(self):
        voices.assign("example", "it", GIOVANNI, "operator")
        sizes = {text: len(b"".join(self.post(text, GIOVANNI).stream))
                 for text in ("Ce l'abbiamo fatta!", "Il resto è come ieri.", "Però il disco è pieno.")}
        first, *later = sizes.values()
        self.assertGreater(first, 0)
        for size in later:
            self.assertGreater(size, first)

    def test_a_word_is_leant_on_in_its_own_language_part_only(self):
        voices.assign("example", "it", GIOVANNI, "operator")
        text = "Il test è pronto, and the test is what you should run."
        self.assertEqual(len(speech.segments(text)), 2)
        for marked, spans in ((text.replace("test", "*test*", 1), [True, False]),
                              (text.replace("the test", "the *test*"), [False, True])):
            tones.Reader("example").feed(marked)
            self.fake.bodies.clear()
            self.said(text)
            self.assertEqual(["control_spans" in b for b in self.fake.bodies], spans)

    def test_a_pause_alone_is_not_audio(self):
        """Bug guarded (Codex review): an engine that gave nothing passed for a sentence of silence."""
        voices.assign("example", "it", GIOVANNI, "operator")
        self.fake.audio = b""
        self.assertEqual(self.post("Però il disco è pieno.", GIOVANNI).status, 503)

    def test_another_instances_voice_or_an_engine_without_tones_is_told_no_tone(self):
        voices.assign("other", "it", GIOVANNI, "operator")
        self.assertEqual(self.said("Ce l'abbiamo fatta!"), speech.ZONOS_TONES[None])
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
        self.assertEqual(tones.of("wisp", "Guardo.").tone, "calm")
        self.assertEqual(tones.of("wisp", "Però il disco è pieno.").tone, "sorry")
        self.assertIs(self.fake.bodies()[-1]["tones"], True)
        self.assertEqual(web_chat._api_messages(chat, voiced=True)[-1]["content"], MARKED)   # the model's session goes on
        self.assertEqual(web_chat._api_messages(chat, voiced=False)[-1]["content"], CLEAN)   # a typed reply copies none

    def test_a_voice_without_tones_is_not_offered_them(self):
        self.wanted.return_value = False
        self.reply()
        self.assertNotIn("tones", self.fake.bodies()[-1])


if __name__ == "__main__":
    unittest.main()
