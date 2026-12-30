"""Co-work display and speech use the same delivery tag boundaries."""
import unittest

from supervisor import delivery_tags


class DeliveryTagsTest(unittest.TestCase):
    def assert_stream(self, text, expected):
        for at in range(len(text) + 1):
            with self.subTest(text=text, cut=at):
                stream = delivery_tags.Stream()
                self.assertEqual(stream.feed(text[:at]) + stream.feed(text[at:]) + stream.finish(), expected)
        stream = delivery_tags.Stream()
        self.assertEqual("".join(map(stream.feed, text)) + stream.finish(), expected)

    def test_spoken_answer_and_written_details(self):
        """Bug guarded: the note tag and its details appeared in the spoken draft."""
        speech = "Sì, fanno l’ECG. Si può prenotare."
        details = "**[Farmacia](https://example.test/info)**, vicino alla stazione.\n\n- **Orario:** al mattino."
        answer = f"[voice] {speech}\n\n[note] {details}"
        self.assertEqual(delivery_tags.split(answer), ("voice", f"{speech}\n\n{details}", speech))
        self.assert_stream(answer, f"[voice] {speech}\n\n")

    def test_resumes_after_note(self):
        """Bug guarded: a note suppressed later speech or put its text into the spoken prefix."""
        answer = '  **[VoCe]** Prima!” [NOTA] Dettagli.\n  > *[voice]* Dopo.\n[FaTtO] Fine.'
        shown = 'Prima!” Dettagli.\n  > Dopo.\nFine.'
        aloud = 'Prima!” Dopo.\nFine.'
        self.assertEqual(delivery_tags.split(answer), ("voice", shown, aloud))
        self.assert_stream(answer, '[voice] ' + aloud)
        self.assertEqual(delivery_tags.shown_offset(answer, len('Prima!” Dopo')), len('Prima!” Dettagli.\n  > Dopo'))

    def test_leading_note_and_adjacent_tags(self):
        """Bug guarded: a whole-answer note lost its Talk fallback, or a tag after another tag was displayed."""
        self.assertEqual(delivery_tags.split("*[nOtE]*\nDettagli.\n[nota] Altri dettagli."),
                         ("note", "Dettagli.\nAltri dettagli.", "Dettagli.\nAltri dettagli."))
        self.assertEqual(delivery_tags.split("[note] Dettagli. [voice] Say this."),
                         ("voice", "Dettagli. Say this.", "Say this."))
        self.assertEqual(delivery_tags.split("[voice]**[note]** Details."), ("note", "Details.", "Details."))
        self.assert_stream("[voice]**[note]** Details.", "[note] Details.")
        self.assert_stream("[voice]\n\n[note] Details.", "[note] Details.")      # else the Mac would read it aloud
        self.assert_stream("[note] Dettagli.", "[note] Dettagli.")

    def test_list_markers(self):
        """Bug guarded: stripping a tag removed a bullet or ate a real status list item."""
        text = "- [done] item\n  * [VoCe] One.\n+ [voice] Two.\n1. [fatto] item\n2) [voice] Three.\n> [voice] Four."
        shown = "- [done] item\n  * One.\n+ Two.\n1. [fatto] item\n2) Three.\n> Four."
        self.assertEqual(delivery_tags.split(text), (None, shown, shown))
        self.assert_stream(text, shown)

    def test_literals(self):
        """Bug guarded: tag lookalikes in links, definitions, prose and code were removed."""
        for text in (
            "[note](https://example.test)\n[voice][ref]\n[note]: https://example.test",
            "**[note]**(https://example.test)\n**[voice]* Other.",
            "Use a [voice] later.\n#347 [done] 2026-11-02",
            "`[note]` is a tag.\nWrite `x [voice] y`.",
            "```example\n[note] Sample.\n```\n~~~\n[voice] Sample.\n~~~",
        ):
            self.assertEqual(delivery_tags.split(text), (None, text, text))
            self.assert_stream(text, text)

    def test_a_stray_backtick_does_not_hide_the_note(self):
        """Bug guarded: one unclosed backtick in the spoken part made the note's tag literal, and it was read aloud."""
        answer = "[voice] Press the ` key.\n\n[note] Details."
        self.assertEqual(delivery_tags.split(answer), ("voice", "Press the ` key.\n\nDetails.", "Press the ` key."))
        self.assert_stream(answer, "[voice] Press the ` key.\n\n")
        self.assert_stream("[voice] Press the ` key.\n[note] Details.", "[voice] Press the ` key.\n")
        self.assert_stream("[voice] Press the ` key. [note] Details.", "[voice] Press the ` key. ")

    def test_a_tag_inside_code_is_text(self):
        """Bug guarded: a tag after a full stop in inline code vanished from the chat and the voice skipped the rest."""
        for text in (
            "Write `x. [note] y` there.",
            "Write `x. [note] y`",
            "Write `x. [note]` there.",
            "Write ``x ` y. [note] z. *[voice]* w`` there.",
            "Write `x. [note] ``y`` z. [note] w` there.",
            "Write ```x. [note] y``` there.",
            "```x. [note] y``` there.",
            "- `x. [note] y`\n> `x! [voce] y`",
            "Look:\n\n```\nx. [note] y\n[note] z\n```\nDone.",
            "~~~ text\nx. [note] y `\n~~~",
            "- ```\n  x. [note] y\n  ```",
        ):
            with self.subTest(text):
                self.assertEqual(delivery_tags.split(text), (None, text, text))
                self.assert_stream(text, text)

    def test_a_note_after_code_is_a_note(self):
        """Bug guarded: ```code``` on one line opened a block that never closed, so the note after it was read aloud."""
        for said in ("Run `x. y`. ", "Run `x. [note] y`. ", "```x``` runs. ", "```x``` runs.\n\n",
                     "Press the \\` key, not `x`. ", "Press the ` key, or ``. ", "Run ``x ` y``. "):
            with self.subTest(said):
                answer = f"[voice] {said}[note] Details."
                self.assertEqual(delivery_tags.split(answer), ("voice", f"{said}Details.", said.strip()))
                self.assert_stream(answer, f"[voice] {said}")
        answer = "[voice] Press the \\` key. [note] Use `x`."
        self.assertEqual(delivery_tags.split(answer).aloud, "Press the \\` key.")

    def test_a_note_before_the_spoken_part(self):
        """Bug guarded: Talk read the note when it came before [voice], and Co-work then said nothing."""
        for note in ("[note] Details.", "[note] Details.\n\n[nota] More.", "[note]\n- One.\n- Two."):
            answer = f"{note}\n\n[voice] It is open. [note] Later."
            parts = delivery_tags.split(answer)
            self.assertEqual((parts.lead, parts.aloud), ("voice", "It is open."))
            self.assert_stream(answer, "[voice] It is open. ")
        self.assertEqual(delivery_tags.split("[note] Details. [done] Saved.")[::2], ("done", "Saved."))
        for alone in ("[note] Details.\n[voice]", "[note] Details.\n[voice] [note]"):      # nothing to say: the note is the answer
            self.assertEqual(delivery_tags.split(alone)[::2], ("note", "Details."))
            self.assert_stream(alone, "[note] Details.\n")

    def test_a_note_after_an_emphasised_sentence(self):
        """Bug guarded: "**It is open.** [note] ..." on one line was read aloud whole, with its tag."""
        for said in ("**It is open.**", "_It is open._", "It is *open*."):
            self.assertEqual(delivery_tags.split(f"[voice] {said} [note] Details."), ("voice", f"{said} Details.", said))
            self.assert_stream(f"[voice] {said} [note] Details.", f"[voice] {said} ")

    def test_the_tag_goes_out_in_the_spelling_the_apps_read(self):
        """Bug guarded: "*[voice]*" reached Talk as it was and was spoken, and "[note](First" became a link."""
        self.assert_stream("[note] Private.\n*[Voce]* Say this.", "[voice] Say this.")
        self.assert_stream("[note]**[note]** (First item)", "[note] (First item)")

    def test_fences_after_a_tag_and_in_a_quote(self):
        """Bug guarded: a fence on the tag's own line was missed, and one closed by ">```" never ended."""
        text = "```\n[note] example\n```"
        self.assertEqual(delivery_tags.split(f"[voice] {text}"), ("voice", text, text))
        quoted = "> ```\n> [voice] example\n>```\n"
        self.assertEqual(delivery_tags.split(f"{quoted}[note] Private.").aloud, quoted.strip())

    def test_releases_text_and_resets_each_step(self):
        """Bug guarded: the stream held back finished speech or discarded a failed tag candidate."""
        stream = delivery_tags.Stream()
        self.assertEqual(stream.feed("Yes. "), "Yes. ")
        self.assertEqual(stream.feed("**[no"), "")
        self.assertEqual(stream.feed("te]**"), "")
        self.assertEqual(stream.feed("(url)"), "**[note]**(url)")
        self.assertEqual(stream.feed("\n[no"), "\n")
        self.assertEqual(stream.finish(), "[no")
        self.assertEqual(stream.feed("[voice] Hello. [note] Written."), "[voice] Hello. ")
        self.assertEqual(stream.finish(), "")
        self.assertEqual(stream.feed("[note]"), "")
        self.assertEqual(stream.finish(), "[note] ")

    def test_a_note_is_said_only_when_the_whole_reply_is_one(self):
        """Bug guarded: a note written before a tool call was read aloud at the end of its step, and a note after words
        already said in an earlier one."""
        note, more, tag = "[note] Private.", "[note] Details.", "[note] "
        for steps, said in (((note, "[voice] Yes."), [tag, "[voice] Yes."]), ((note, "Yes."), [tag, "Yes."]),
                            (("[voice] Let me look.", more), ["[voice] Let me look.", tag]),
                            (("Let me look.", note, "[done] Saved."), ["Let me look.", tag, "[done] Saved."]),
                            ((note, more), [tag, more]), ((note, note, more), [tag, tag, more]), ((more,), [more]),
                            ((note, "[note] "), [tag, note]), ((note, ""), [tag, note])):            # nothing after it: Talk is never silent
            with self.subTest(steps):
                stream = delivery_tags.Stream()
                self.assertEqual([stream.feed(text) + stream.finish(last=i == len(steps)) for i, text in enumerate(steps, 1)], said)
                self.assertEqual(stream.finish(), "")          # the relay's last call, after every step
