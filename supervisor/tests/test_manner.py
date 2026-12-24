"""Device-measured spoken manner (supervisor/manner.py)."""
from __future__ import annotations

import json
import unittest

from supervisor import manner


def payload(phrases, **extra):
    return json.dumps({"phrases": phrases, **extra})


class MannerTest(unittest.TestCase):
    def test_parse_and_lines_match_spec_example(self):
        raw = payload([{
            "text": "va bene",
            "pause_before_s": 1.2,
            "ending": "rising",
            "ending_st": 4.1,
            "stressed": ["bene"],
            "pace": "slower",
            "reads_as": "question",
            "reads_as_confidence": "medium",
            "confidence": "high",
            "extra_ignored": 42,
        }], unknown_top="ignored")
        parsed = manner.parse(raw, "Allora, va bene!")
        self.assertEqual(parsed, {"phrases": [{
            "text": "va bene",
            "confidence": "high",
            "pause_before_s": 1.2,
            "ending": "rising",
            "ending_st": 4.1,
            "pace": "slower",
            "stressed": ["bene"],
            "reads_as": "question",
            "reads_as_confidence": "medium",
        }]})
        self.assertEqual(
            manner.lines(parsed),
            "- «va bene»: after a pause of 1.2 s; the pitch rises at the end (+4.1 semitones); "
            "stress on «bene»; slower than usual; it may be a question (medium confidence)",
        )

    def test_all_enums_and_medium_confidence_note(self):
        raw = payload([
            {"text": "first part", "ending": "falling", "ending_st": -2.5, "pitch": "lower",
             "loudness": "softer", "pace": "faster", "stressed": ["first", "part"],
             "reads_as": "question", "reads_as_confidence": "low", "confidence": "medium"},
            {"text": "second part", "ending": "level", "ending_st": 0, "pitch": "higher",
             "loudness": "louder", "confidence": "high"},
        ])
        parsed = manner.parse(raw, "First part, second part.")
        out = manner.lines(parsed).splitlines()
        self.assertEqual(out[0],
                         "- «first part»: the pitch falls at the end (-2.5 semitones); "
                         "stress on «first» and «part»; lower pitch than usual; softer than usual; "
                         "faster than usual; it may be a question (low confidence) "
                         "(measured with medium confidence)")
        self.assertEqual(out[1],
                         "- «second part»: the pitch stays level at the end (0.0 semitones); "
                         "higher pitch than usual; louder than usual")

    def test_drops_non_contiguous_and_empty_measurement_phrases_silently(self):
        # Casefold, NFC/NFD accents, digits, and punctuation stripped.
        raw = payload([
            {"text": "perche\u0301 2", "pace": "slower", "confidence": "high"},      # matches "Perché 2!"
            {"text": "allora 2", "pace": "slower", "confidence": "high"},            # non-contiguous
            {"text": "not here", "pace": "slower", "confidence": "high"},            # absent
            {"text": "allora", "confidence": "high"},                                # nothing beyond text+confidence
            {"text": "allora", "stressed": [], "reads_as_confidence": "low", "confidence": "high"},
        ])
        parsed = manner.parse(raw, "Allora, perché 2!")
        self.assertEqual([p["text"] for p in parsed["phrases"]], ["perche\u0301 2"])

        # Nothing left returns None.
        self.assertIsNone(manner.parse(payload([{"text": "missing", "pace": "slower", "confidence": "high"}]), "hello"))
        self.assertIsNone(manner.parse(payload([{"text": "hello", "confidence": "high"}]), "hello"))
        self.assertIsNone(manner.parse(payload([]), "hello"))

    def test_a_stressed_word_that_is_not_in_the_phrase_costs_only_itself(self):
        parsed = manner.parse(payload([{"text": "one two", "ending": "rising", "stressed": ["three", "two"],
                                        "confidence": "high"}]), "one two")
        self.assertEqual(parsed["phrases"], [{"text": "one two", "ending": "rising", "stressed": ["two"],
                                              "confidence": "high"}])

    def test_contraction_and_apostrophe_stressed_words(self):
        parsed = manner.parse(payload([{"text": "don't stop", "stressed": ["don't"], "confidence": "high"}]),
                              "Please don't stop now")
        self.assertEqual(parsed["phrases"][0]["stressed"], ["don't"])

    def test_invalid_inputs_raise_short_value_error_without_content(self):
        secret = "SECRET_TOKEN_XYZ"
        bad_cases = [
            "not json " + secret,
            json.dumps([1, 2]),
            json.dumps({"other": []}),
            json.dumps({"phrases": "nope"}),
            payload([{"text": "a", "pace": "slower", "confidence": "high"}] * 41),
            payload([{"text": "a", "pace": "slower", "confidence": "high", "pad": "x" * 17000}]),
            '{"phrases":[{"text":"a","pause_before_s":NaN,"confidence":"high"}]}',
            '{"phrases":[{"text":"a","ending_st":Infinity,"confidence":"high"}]}',
            '{"phrases":[{"text":"a","ending_st":-Infinity,"confidence":"high"}]}',
            payload(["not a dict"]),
            payload([{"confidence": "high", "pace": "slower"}]),
            payload([{"text": 123, "confidence": "high", "pace": "slower"}]),
            payload([{"text": secret, "pace": "slower"}]),
            payload([{"text": secret, "confidence": "low", "pace": "slower"}]),
            payload([{"text": secret, "confidence": "high", "pause_before_s": True}]),
            payload([{"text": secret, "confidence": "high", "pause_before_s": -0.1}]),
            payload([{"text": secret, "confidence": "high", "pause_before_s": 60.1}]),
            payload([{"text": secret, "confidence": "high", "ending_st": False}]),
            payload([{"text": secret, "confidence": "high", "ending_st": 36.1}]),
            payload([{"text": secret, "confidence": "high", "ending_st": -36.1}]),
            payload([{"text": secret, "confidence": "high", "ending": "flat"}]),
            payload([{"text": secret, "confidence": "high", "pitch": "medium"}]),
            payload([{"text": secret, "confidence": "high", "loudness": "quiet"}]),
            payload([{"text": secret, "confidence": "high", "pace": "normal"}]),
            payload([{"text": secret, "confidence": "high", "reads_as": "command"}]),
            payload([{"text": secret, "confidence": "high", "reads_as": "question", "reads_as_confidence": "high"}]),
            payload([{"text": "one two three", "confidence": "high", "stressed": "one"}]),
            payload([{"text": "one two three", "confidence": "high", "stressed": ["one", "two", "three"]}]),
            payload([{"text": "one two", "confidence": "high", "stressed": [1]}]),
            payload([{"text": "one", "confidence": "high", "ending": None}]),
        ]
        for raw in bad_cases:
            with self.subTest(raw=raw[:80]):
                with self.assertRaises(ValueError) as ctx:
                    manner.parse(raw, f"{secret} one two three a")
                msg = str(ctx.exception)
                self.assertNotIn(secret, msg)
                self.assertNotIn("\n", msg)
                self.assertLessEqual(len(msg), 100)

    def test_merge_combines_in_order(self):
        a = manner.parse(payload([{"text": "first", "pace": "slower", "confidence": "high"}]), "first")
        b = manner.parse(payload([{"text": "second", "pitch": "higher", "confidence": "medium"}]), "second")
        self.assertIsNone(manner.merge([]))
        self.assertIsNone(manner.merge([None]))
        merged = manner.merge([None, a, None, b])
        self.assertEqual([p["text"] for p in merged["phrases"]], ["first", "second"])

    def test_lines_collapses_truncates_phrase_and_caps_whole_at_4000(self):
        long_phrase = "word\n" + "a" * 150
        one = manner.lines({"phrases": [{"text": long_phrase, "pace": "slower", "confidence": "high"}]})
        self.assertNotIn("\n", one)
        quoted = one.split("«", 1)[1].split("»", 1)[0]
        self.assertEqual(len(quoted), 120)
        self.assertTrue(quoted.endswith("…"))

        many = {"phrases": [
            {"text": f"phrase number {i} " + "w" * 90, "pause_before_s": 1.2, "ending": "rising",
             "ending_st": 3.5, "pace": "slower", "reads_as": "question", "reads_as_confidence": "medium",
             "confidence": "medium"}
            for i in range(40)
        ]}
        rendered = manner.lines(many)
        self.assertLessEqual(len(rendered), 4000)
        self.assertGreater(len(rendered), 3500)
        for line in rendered.splitlines():
            self.assertTrue(line.startswith("- «"))
            self.assertTrue(line.endswith("(measured with medium confidence)"))


if __name__ == "__main__":
    unittest.main()
