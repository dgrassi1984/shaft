"""The tone of a spoken sentence (tones.py): its mark never reaches the chat, the stream or the voice, and the sentence
it began is said in that tone, whichever app asks for it."""
from __future__ import annotations

import json
import struct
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
        for text in ("See [the notes](https://example.com) and [1].", "An open [", "[to", "[done] Fatto.", "a [tone] of", "The range starts at [e"):
            self.assertEqual(tones.strip(text), text)
        self.assertEqual(tones.strip("Fatto. [tone: hap"), "Fatto. ")      # a reply stopped inside a mark
        self.assertEqual(tones.strip("Good night *friend [e", cut=True), "Good night *friend")
        for start in ("[", "[e", "[en", "[end", "[end ta"):
            self.assertEqual(tones.strip("Good night. " + start, cut=True), "Good night. [" if start == "[" else "Good night.")

    def test_end_talk_is_removed_at_every_stream_cut_without_affecting_speech(self):
        for mark in ("[end talk]", "[ END_TALK ]", "[\tEND - TALK\t]"):
            text = "Good night. " + mark
            for lean in (True, False):
                for cut in range(len(text) + 1):
                    reader = tones.Reader("example", lean)
                    self.assertEqual(reader.feed(text[:cut]) + reader.feed(text[cut:]) + reader.finish(),
                                     "Good night.", (mark, lean, cut))
                    self.assertEqual(tones.of("example", "Good night."), tones.PLAIN)
                reader = tones.Reader(lean=lean)
                self.assertEqual("".join(map(reader.feed, text)) + reader.finish(), "Good night.")
                for cut in range(mark.lower().index("d") + 1, len(mark)):
                    self.assertEqual(tones.strip("Good night. " + mark[:cut], lean), "Good night.")
            self.assertTrue(tones.ends_talk(text))
        reader = tones.Reader("example")
        self.assertEqual(reader.feed("[tone: warm] Good [end talk] night.") + reader.finish(), "Good night.")
        self.assertEqual(tones.of("example", "Good night."), tones.Said("warm"))
        self.assertEqual(tones.strip("Good night. [pause: short] [end talk] [tone: warm] "), "Good night.")

    def test_only_a_final_end_talk_mark_outside_code_closes(self):
        self.assertTrue(tones.ends_talk("Good night. [end talk]**! [tone: warm] [pause: long]\n"))
        self.assertTrue(tones.ends_talk("~~~\nexample\n~~~~\nGood night. [end talk]"))
        self.assertTrue(tones.ends_talk("Try `quit`. Good night. [end talk]"))
        self.assertTrue(tones.ends_talk("> See you at 5.\n\nFine. Good night. [end talk]"))
        self.assertTrue(tones.ends_talk("Good night,\n    until tomorrow. [end talk]"))
        for text in ("[end talk]", "[tone: calm] [end talk]!", "Good night. [end talk] One more thing.",
                     "Good night. `[end talk]`", 'It says "good night [end talk]"', "It says «good night [end talk]».", "Good night. `\n[end talk]", "Good night.\n```text\n[end talk]",
                     "> Good night. [end talk]", "> Good night.\n[end talk]", "# Like this\n    Good night. [end talk]", "He wrote:\n\n> Good night.\n> [end talk]", "Like this:\n\n    Good night. [end talk]",
                     "Like this:\n\n\tGood night.\n\t[end talk]", "Good night.\n~~~\n[end talk]", "Good night.\n> ~~~\n> [end talk]",
                     "Good night.\n```text\n``` [end talk]"):
            self.assertFalse(tones.ends_talk(text), text)

    def test_ironic_aliases(self):
        """Bug guarded: Italian and English aliases leave dry irony unvoiced."""
        for alias in ("ironic", "ironico", "ironica", "sarcastic"):
            tones.Reader("example").feed(f"[ToNo: {alias.upper()} forte] Che fortuna.")
            self.assertEqual(tones.of("example", "Che fortuna."), tones.Said("ironic", True))

    def test_pause_marks_and_spacing_at_every_stream_cut(self):
        """Bugs guarded: split pause marks leak, ordinary brackets vanish, or removing marks joins words."""
        cases = (
            ("[ \tPAUSA\t: \tLUNGA\t] E poi arriva [pause: long] la sorpresa.", "E poi arriva la sorpresa."),
            ("A[pause: short] b[pause: surprise really]c [pausa: breve] D.", "A b c D."),
            ("A [pause]\t[pausa] [pause long][pausa corta] B[pausa lunga]2.", "A B 2."),
            ("A[tone: warm] b[tone: ironic]c [tone: warm] D.", "A b c D."),
            ("A [pause button] and [pausa pranzo], [pauseable] and [p].", "A [pause button] and [pausa pranzo], "
             "[pauseable] and [p]."),
        )
        for text, clean in cases:
            for cut in range(len(text) + 1):
                reader = tones.Reader()
                got = reader.feed(text[:cut]) + reader.feed(text[cut:]) + reader.finish()
                self.assertEqual(got, clean, (text, cut))
            reader = tones.Reader(lean=False)
            self.assertEqual("".join(map(reader.feed, text)) + reader.finish(), clean)
            self.assertEqual(talk.unmarked(text), clean)          # what the instance keeps is what the app shows
        for open_mark in ("[pause", "[pausa:", "[pause lo", "[pause: long", "[pausa: anything"):
            self.assertEqual(tones.strip("Go. " + open_mark, lean=False), "Go. ")
        self.assertEqual(tones.strip("Keep [pause: here\nNext line."), "Keep [pause: here\nNext line.")

    def test_pauses_keep_the_tone_and_use_word_positions(self):
        """Bugs guarded: a pause resets a tone or attaches to the wrong sentence or occurrence."""
        marked = ("[pausa: breve] [tone: warm] [voice] No, no[pause] [pausa lunga] e [no](https://example.com)."
                  "[pause long] [tone: ironic] Certo.[pause]")
        for cut in range(len(marked) + 1):
            reader = tones.Reader("example")
            reader.feed(marked[:cut])
            reader.feed(marked[cut:])
            reader.finish()
            self.assertEqual(tones.of("example", "No, no e no."), tones.Said("warm", pauses=(("no", 1, "long"),)))
            self.assertEqual(tones.of("example", "Certo."), tones.Said("ironic", turn=True, later=True, before="long"))
            self.assertEqual(tones.of("example", "No, no e no. Certo.").pauses, (("no", 1, "long"), ("no", 2, "long")))
        tones.Reader("example").feed("[tone: warm] E poi arriva [pause: long] la sorpresa.[pause] Poi vediamo.")
        self.assertEqual(tones.of("example", "E poi arriva la sorpresa."),
                         tones.Said("warm", pauses=(("arriva", 0, "long"),)))
        self.assertEqual(tones.of("example", "Poi vediamo."), tones.Said(turn=True, later=True, before="short"))
        tones.Reader("example").feed("[tone: warm] [The report][pause](https://example.com) is ready.")
        self.assertEqual(tones.of("example", "The report is ready."),
                         tones.Said("warm", pauses=(("report", 0, "short"),)))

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
            self.assertEqual(talk.TONE_MARK.sub("", f"[tone: {tone}] Fine."), "Fine.")
        self.assertEqual(talk.TONE_MARK.sub("", "[pause: long] Fine."), "Fine.")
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
            for sentence, said in (("Ci siamo.", tones.Said("warm", True)),
                                   ("Il conto è già chiuso, già da ieri.",
                                    tones.Said(lean=("già", 0), turn=True, later=True)),
                                   ("Partiamo domani.", tones.Said("firm", False, ("domani", 0), True, True)),
                                   ("Alle nove.", tones.Said("firm", later=True)),
                                   ("Con calma.", tones.Said("calm", True, turn=True, later=True))):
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

    def test_a_missing_word_does_not_create_a_pause(self):
        """Bug guarded: a missing occurrence puts a pause after the wrong word."""
        said = tones.Said(pauses=(("no", 1, "long"), ("yes", 0, "short")))
        self.assertEqual(speech.pauses_at(said, "No, then (yes), then go."), {15: "short"})

    def test_a_sentence_of_its_own_is_found_before_the_same_words_in_another(self):
        tones.Reader("wisp").feed("Ho detto *no*. No.")
        self.assertIsNone(tones.of("wisp", "No.").lean)
        tones.Reader("wisp").feed("[tone: happy] Go. *Home* is ready. Go home.")
        self.assertEqual(tones.of("wisp", "Go home."), tones.Said(later=True))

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
        for unit in ("*Go*. ", "*Go*. [pause] "):
            start = time.process_time()
            tones.Reader("wisp").feed(unit * 4000)
            tones.of("wisp", "Missing.")
            self.assertLess(time.process_time() - start, 0.5)

    def test_a_delivery_tag_is_no_sentence(self):
        tones.Reader("wisp").feed("[voice] [tone: warm] Usa [note] per questo.")
        self.assertEqual(tones.of("wisp", "Usa [note] per questo.").tone, "warm")
        for text in ("[voice] [tone: warm] Ciao!", "[tone: warm] [voice] Ciao!"):
            tones.Reader("wisp").feed(text)
            self.assertEqual(tones.of("wisp", "Ciao!"), tones.Said("warm"), text)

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

    def test_explicit_pauses_keep_emphasis_and_override_a_language_switch(self):
        """Bugs guarded: splitting loses emphasis offsets or adds a language gap to the requested pause."""
        voices.assign("example", "it", GIOVANNI, "operator")
        marked = "Il test *è* [pause] pronto, [pause: long] and the test is what you should run."
        text = tones.Reader("example").feed(marked)
        voiced = struct.pack("<h", 16383)
        self.fake.audio = struct.pack("<f", .5) + bytes(400)
        self.fake.rates = [1000] * 3
        leveler = mock.Mock(side_effect=speech.Leveler)
        with mock.patch.object(speech, "Leveler", leveler):
            audio = b"".join(self.post(text, GIOVANNI).stream)
        first, second, third = self.fake.bodies
        self.assertEqual([b["language"] for b in self.fake.bodies], ["it", "it", "en_us"])
        self.assertEqual(first["text"], "Il test è,")
        span, = first["control_spans"]
        self.assertEqual(first["text"][span["start"]:span["end"]], "è")
        self.assertEqual(second["text"], " pronto,")
        self.assertEqual(third["text"], " and the test is what you should run.")
        self.assertEqual(leveler.call_args_list, [mock.call(1000, later) for later in (False, True, True)])
        self.assertEqual(audio, voiced + bytes(1000) + voiced + bytes(2200) + voiced + bytes(200))

    def test_exact_pause_lengths_and_the_first_stretch_streams(self):
        """Bugs guarded: pauses replace speech, retain its tail, or delay the first stretch."""
        voice = "server:zonos:rupert"
        voices.assign("example", "en", voice, "operator")
        self.fake.audio = struct.pack("<f", .5) + bytes(400)
        voiced = struct.pack("<h", 16383)
        sizes = []
        for kind, samples in (("short", 500), ("long", 1100)):
            self.fake.bodies.clear()
            self.fake.rates = [1000, 1000]
            self.fake.release.clear()
            text = tones.Reader("example").feed(f'And what I say is ("yes") [pause: {kind}] this is fine.')
            response = self.post(text, voice)
            self.assertEqual(response.status, 200, response.body)
            self.assertEqual(next(response.stream), voiced)
            self.assertEqual([b["text"] for b in self.fake.bodies], ['And what I say is ("yes")…'])
            self.fake.release.set()
            rest = b"".join(response.stream)
            self.assertEqual(rest, bytes(samples * 2) + voiced + bytes(200))
            self.assertEqual([b["text"] for b in self.fake.bodies], ['And what I say is ("yes")…', " this is fine."])
            sizes.append(len(rest) // 2)
        self.assertEqual(sizes[1] - sizes[0], 600)

    def test_client_leaving_before_a_pause_skips_the_next_request(self):
        """Bug guarded: generation starts on the next words after the client left before the pause."""
        voices.assign("example", "it", GIOVANNI, "operator")
        self.fake.audio = struct.pack("<f", .5) + bytes(400)
        self.fake.rates = [1000]
        text = tones.Reader("example").feed("Va bene [pause] così.")
        self.fake.release.clear()                   # the first stretch is still being said
        response = self.post(text, GIOVANNI)
        self.assertEqual(next(response.stream), struct.pack("<h", 16383))
        response.stream.close()
        self.fake.release.set()
        self.assertEqual([b["text"] for b in self.fake.bodies], ["Va bene,"])

    def test_a_tone_change_does_not_wait_for_the_first_loud_sound(self):
        """Bug guarded: the quiet start of a sentence in a new tone was held back, and its first sound came later."""
        voices.assign("example", "it", GIOVANNI, "operator")
        self.fake.release.clear()                   # only the first, silent bytes have arrived
        self.fake.rates, self.fake.audios = [1000], [bytes(400) + struct.pack("<f", .5)]
        text = tones.Reader("example").feed("Va bene. [tone: happy] Che bello.")
        response = self.post(text.split(". ")[1], GIOVANNI)
        self.assertEqual(set(next(response.stream)), {0})
        self.assertFalse(self.fake.release.is_set())
        self.fake.release.set()
        self.assertIn(struct.pack("<h", 16383), b"".join(response.stream))

    def test_a_stretch_said_in_silence_is_asked_for_again(self):
        """Bug guarded: ZONOS gave only silence for "Aspetta" one time in eight, and the word was never heard."""
        voices.assign("example", "it", GIOVANNI, "operator")
        voiced, silent = struct.pack("<f", .5), bytes(400)
        for marked, texts in (("Aspetta [pause: long] ho capito.", ["Aspetta,", "Aspetta,", " ho capito."]),
                              ("Aspetta.", ["Aspetta.", "Aspetta."])):
            self.fake.bodies.clear()
            self.fake.rates = [1000] * len(texts)
            self.fake.audios = [silent, voiced, voiced]
            text = tones.Reader("example").feed(marked)
            audio = b"".join(self.post(text, GIOVANNI).stream)
            self.assertEqual([b["text"] for b in self.fake.bodies], texts)
            self.assertEqual(audio.count(struct.pack("<h", 16383)), len(texts) - 1)
        self.fake.bodies.clear()
        self.fake.audio, self.fake.audios, self.fake.rates = silent, [], []
        b"".join(self.post("Aspetta.", GIOVANNI).stream)
        self.assertEqual(len(self.fake.bodies), speech.TRIES)

    def test_the_explicit_pause_before_a_sentence_wins_over_the_tone_change(self):
        """Bug guarded: a sentence starts with both pause lengths added together."""
        voices.assign("example", "it", GIOVANNI, "operator")
        tones.Reader("example").feed("Va bene. [pause: long] [tone: ironic] Certo.")
        self.fake.audio = struct.pack("<f", .5)
        self.fake.rates = [1000]
        self.assertEqual(b"".join(self.post("Certo.", GIOVANNI).stream), bytes(2200) + struct.pack("<h", 16383))

    def test_a_pause_alone_is_not_audio(self):
        """Bug guarded (Codex review): an engine that gave nothing passed for a sentence of silence."""
        voices.assign("example", "it", GIOVANNI, "operator")
        self.fake.audio = b""
        self.assertEqual(self.post("Però il disco è pieno.", GIOVANNI).status, 503)
        tones.Reader("example").feed("Va bene. [pause: long] Certo [pause] che sì.")
        self.assertEqual(self.post("Certo che sì.", GIOVANNI).status, 503)
        tones.Reader("example").feed("Va bene. [pause: long] Certo.")
        self.fake.audio = bytes(400)
        self.assertEqual(self.post("Certo.", GIOVANNI).status, 503)

    def test_emotion_off_or_a_voice_without_tones_speaks_the_clean_text_once(self):
        """Bug guarded: an inline pause still splits a reply for a voice that ignores tone marks."""
        voices.assign("example", "it", GIOVANNI, "operator")
        text = tones.Reader("example", lean=False).feed("È proprio [pause: long] così.")
        self.assertEqual(text, "È proprio così.")
        voices.set_emotion("example", False)
        self.assertIsNone(self.said(text))
        voices.set_emotion("example", True)
        (speech.ZONOS / "gguf" / "steer.gguf").unlink()
        self.assertIsNone(self.said(text))
        self.assertEqual([b["text"] for b in self.fake.bodies], [text, text])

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

    def test_no_pause_mark_is_streamed_shown_or_saved(self):
        """Bug guarded: a pause mark is shown, or the model's open session is lost over a reply it did not write so."""
        marked = "[tone: ironic] Che [pause: long] sorpresa."
        clean = "Che sorpresa."
        self.fake.script = [*(event("draft", text=c) for c in marked), event("step_end", answer=True),
                            chunk({"content": marked}), chunk({}, "stop", interjections_heard=0), DONE]
        chat, events = self.reply()
        self.assertEqual("".join(e["text"] for e in events if e["type"] == "draft"), clean)
        self.assertEqual(chat["turns"][-1]["content"], clean)
        self.assertNotIn("pause:", json.dumps((events, web_chat.build("wisp", chat, []))))
        self.assertEqual(web_chat._api_messages(chat, voiced=True)[-1]["content"], marked)
        self.assertEqual(tones.of("wisp", clean), tones.Said("ironic", pauses=(("che", 0, "long"),)))


if __name__ == "__main__":
    unittest.main()
