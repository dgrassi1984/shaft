"""Device-measured spoken manner (supervisor/manner.py)."""
from __future__ import annotations

import copy
import json
import unittest

from supervisor import manner

FINAL_LINE = "What is not mentioned was ordinary or could not be measured: do not read it as a flat delivery."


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
            "stress on «bene»; slower than usual; it may be a question (medium confidence)\n"
            + FINAL_LINE,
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
        self.assertEqual(len(out), 3)
        self.assertEqual(out[0],
                         "- «first part»: the pitch falls at the end (-2.5 semitones); "
                         "stress on «first» and «part»; lower pitch than usual; softer than usual; "
                         "faster than usual; it may be a question (low confidence) "
                         "(measured with medium confidence)")
        self.assertEqual(out[1],
                         "- «second part»: the pitch stays level at the end (0.0 semitones); "
                         "higher pitch than usual; louder than usual")
        self.assertEqual(out[2], FINAL_LINE)

    def test_phrase_relative_numbers_and_companion_rules(self):
        raw = payload([
            {
                "text": "first part",
                "pause_before_s": 0.6,
                "pause_usual_s": 0.2,
                "pitch": "higher",
                "pitch_st": 3.0,
                "loudness": "louder",
                "loudness_db": 6.4,
                "pace": "slower",
                "pace_pct": -20.2,
                "confidence": "high",
            },
            {
                "text": "second part",
                "pitch": "lower",
                "pitch_st": -2.5,
                "loudness": "softer",
                "loudness_db": -5.6,
                "pace": "faster",
                "pace_pct": 15.1,
                "pause_usual_s": 0.3,   # dropped without pause_before_s
                "confidence": "high",
            },
            {
                # Numbers alone without their companion words never keep a phrase.
                "text": "third part",
                "pause_usual_s": 0.2,
                "pitch_st": 3.0,
                "loudness_db": 6.0,
                "pace_pct": -20.0,
                "confidence": "high",
            },
        ])
        parsed = manner.parse(raw, "First part, second part, third part.")
        self.assertEqual(len(parsed["phrases"]), 2)
        self.assertNotIn("pause_usual_s", parsed["phrases"][1])
        out = manner.lines(parsed).splitlines()
        self.assertEqual(
            out[0],
            "- «first part»: after a pause of 0.6 s (usually 0.2 s); "
            "3.0 semitones higher pitch than usual; 6 dB louder than usual; 20% slower than usual",
        )
        self.assertEqual(
            out[1],
            "- «second part»: 2.5 semitones lower pitch than usual; 6 dB softer than usual; 15% faster than usual",
        )
        self.assertEqual(out[2], FINAL_LINE)

        # Phrase with only orphan numbers returns None overall.
        self.assertIsNone(manner.parse(payload([{
            "text": "only nums",
            "pause_usual_s": 0.2,
            "pitch_st": 2.0,
            "loudness_db": -3.0,
            "pace_pct": 10.0,
            "confidence": "high",
        }]), "only nums"))

    def test_turn_not_compared_and_unmeasured_rendering(self):
        raw = payload(
            [{
                "text": "va bene",
                "pause_before_s": 0.6,
                "ending": "rising",
                "ending_st": 3.2,
                "confidence": "high",
            }],
            turn={
                "pace": "slower",
                "pace_pct": -20,
                "pitch": "higher",
                "pitch_st": 3.0,
                "loudness": "louder",
                "loudness_db": 6,
                "pitch_range": "wider",
                "pitch_range_st": 9.0,
                "pitch_range_usual_st": 5.0,
                "ignored_key": 123,
            },
            not_compared={
                "loudness": "input_changed",
                "pitch": "learning",
                "pace": "learning",
                "pauses": "unmeasured",
                "unknown_cue": "learning",
            },
            unmeasured=2,
        )
        parsed = manner.parse(raw, "va bene")
        self.assertEqual(parsed["unmeasured"], 2)
        self.assertEqual(
            parsed["not_compared"],
            {"loudness": "input_changed", "pitch": "learning", "pace": "learning", "pauses": "unmeasured"},
        )
        self.assertEqual(
            manner.lines(parsed).splitlines(),
            [
                "- Whole message: 20% slower than usual; pitch 3.0 semitones higher than usual; "
                "6 dB louder than usual; wider pitch range than usual (9.0 semitones, usually 5.0)",
                "- «va bene»: after a pause of 0.6 s; the pitch rises at the end (+3.2 semitones)",
                "- Not compared with their usual voice: loudness (the microphone or its level changed), "
                "pitch and pace (not enough speech heard yet), pauses (could not be measured this time)",
                "- 2 other parts could not be measured (noise or another sound)",
                FINAL_LINE,
            ],
        )

        # Turn without numbers uses present wording; singular unmeasured uses "1 other part".
        no_nums = manner.parse(
            payload([], turn={"pace": "slower", "pitch": "higher", "loudness": "louder", "pitch_range": "narrower"},
                    unmeasured=1),
            "hello",
        )
        self.assertEqual(no_nums, {
            "phrases": [],
            "turn": {"pace": "slower", "pitch": "higher", "loudness": "louder", "pitch_range": "narrower"},
            "unmeasured": 1,
        })
        self.assertEqual(
            manner.lines(no_nums).splitlines(),
            [
                "- Whole message: slower than usual; higher pitch than usual; louder than usual; "
                "narrower pitch range than usual",
                "- 1 other part could not be measured (noise or another sound)",
                FINAL_LINE,
            ],
        )

    def test_turn_only_and_dropping_empty_metadata(self):
        # Turn-only payload with empty phrases list is kept.
        turn_only = manner.parse(payload([], turn={"pace": "faster", "pace_pct": 25}, unmeasured=0), "hello")
        self.assertEqual(turn_only, {"phrases": [], "turn": {"pace": "faster", "pace_pct": 25.0}})
        self.assertNotIn("unmeasured", turn_only)
        self.assertEqual(
            manner.lines(turn_only),
            "- Whole message: 25% faster than usual\n" + FINAL_LINE,
        )

        # Turn with only orphan numbers or unknown keys is dropped; alone -> None.
        self.assertIsNone(manner.parse(payload([], turn={"pitch_st": 3.0, "pitch_range_st": 9.0, "extra": 1}), "hi"))
        # not_compared and/or unmeasured alone without phrases or turn -> None.
        self.assertIsNone(manner.parse(payload([], not_compared={"pitch": "learning"}, unmeasured=3), "hi"))
        self.assertIsNone(manner.parse(
            payload([{"text": "absent", "pace": "slower", "confidence": "high"}],
                    not_compared={"pitch": "learning"}, unmeasured=1),
            "hello",
        ))

        # pauses in not_compared is omitted unless a phrase has pause_before_s without pause_usual_s.
        with_usual = manner.parse(
            payload([{"text": "hi", "pause_before_s": 0.6, "pause_usual_s": 0.2, "confidence": "high"}],
                    not_compared={"pauses": "learning"}),
            "hi",
        )
        self.assertEqual(
            manner.lines(with_usual).splitlines(),
            ["- «hi»: after a pause of 0.6 s (usually 0.2 s)", FINAL_LINE],
        )
        no_pause = manner.parse(
            payload([{"text": "hi", "pace": "slower", "confidence": "high"}],
                    not_compared={"pauses": "learning", "pitch": "unmeasured"}),
            "hi",
        )
        self.assertEqual(
            manner.lines(no_pause).splitlines(),
            [
                "- «hi»: slower than usual",
                "- Not compared with their usual voice: pitch (could not be measured this time)",
                FINAL_LINE,
            ],
        )

    def test_bare_ok_rising_renders_as_possible_question_never_approval(self):
        raw = payload([{
            "text": "OK?",
            "ending": "rising",
            "ending_st": 4.2,
            "reads_as": "question",
            "reads_as_confidence": "medium",
            "confidence": "high",
        }])
        parsed = manner.parse(raw, "OK?")
        rendered = manner.lines(parsed)
        self.assertIn("- «OK?»:", rendered)
        self.assertIn("the pitch rises at the end (+4.2 semitones)", rendered)
        self.assertIn("it may be a question", rendered)
        lowered = rendered.casefold()
        for forbidden in ("confirm", "approve", "agree", "consent", "accept"):
            self.assertNotIn(forbidden, lowered)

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
        self.assertEqual(manner.lines(None), "")
        self.assertEqual(manner.lines({"phrases": []}), "")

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
            json.dumps({"turn": {"pace": "slower"}}),                                # phrases still required
            json.dumps({"phrases": "nope"}),
            payload([{"text": "a", "pace": "slower", "confidence": "high"}] * 41),
            payload([{"text": "a", "pace": "slower", "confidence": "high", "pad": "x" * 17000}]),
            '{"phrases":[{"text":"a","pause_before_s":NaN,"confidence":"high"}]}',
            '{"phrases":[{"text":"a","ending_st":Infinity,"confidence":"high"}]}',
            '{"phrases":[{"text":"a","ending_st":-Infinity,"confidence":"high"}]}',
            '{"phrases":[],"turn":{"pace":"slower","pace_pct":NaN}}',
            payload(["not a dict"]),
            payload([{"confidence": "high", "pace": "slower"}]),
            payload([{"text": 123, "confidence": "high", "pace": "slower"}]),
            payload([{"text": secret, "pace": "slower"}]),
            payload([{"text": secret, "confidence": "low", "pace": "slower"}]),
            payload([{"text": secret, "confidence": "high", "pause_before_s": True}]),
            payload([{"text": secret, "confidence": "high", "pause_before_s": -0.1}]),
            payload([{"text": secret, "confidence": "high", "pause_before_s": 60.1}]),
            payload([{"text": secret, "confidence": "high", "pause_usual_s": True}]),
            payload([{"text": secret, "confidence": "high", "pause_usual_s": -0.1}]),
            payload([{"text": secret, "confidence": "high", "pause_usual_s": 60.1}]),
            payload([{"text": secret, "confidence": "high", "ending_st": False}]),
            payload([{"text": secret, "confidence": "high", "ending_st": 36.1}]),
            payload([{"text": secret, "confidence": "high", "ending_st": -36.1}]),
            payload([{"text": secret, "confidence": "high", "pitch_st": True}]),
            payload([{"text": secret, "confidence": "high", "pitch_st": -36.1}]),
            payload([{"text": secret, "confidence": "high", "pitch_st": 36.1}]),
            payload([{"text": secret, "confidence": "high", "loudness_db": False}]),
            payload([{"text": secret, "confidence": "high", "loudness_db": -60.1}]),
            payload([{"text": secret, "confidence": "high", "loudness_db": 60.1}]),
            payload([{"text": secret, "confidence": "high", "pace_pct": True}]),
            payload([{"text": secret, "confidence": "high", "pace_pct": -95.1}]),
            payload([{"text": secret, "confidence": "high", "pace_pct": 400.1}]),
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
            payload([], turn="fast"),
            payload([], turn=None),
            payload([], turn={"pitch": "flat"}),
            payload([], turn={"pitch": "higher", "pitch_st": 37}),
            payload([], turn={"pitch": "higher", "pitch_st": True}),
            payload([], turn={"loudness": "quiet"}),
            payload([], turn={"loudness": "louder", "loudness_db": -61}),
            payload([], turn={"pace": "brisk"}),
            payload([], turn={"pace": "faster", "pace_pct": 401}),
            payload([], turn={"pace": "slower", "pace_pct": -96}),
            payload([], turn={"pitch_range": "flat"}),
            payload([], turn={"pitch_range": "wider", "pitch_range_st": -0.1}),
            payload([], turn={"pitch_range": "wider", "pitch_range_st": 60.1}),
            payload([], turn={"pitch_range": "wider", "pitch_range_usual_st": -1}),
            payload([], turn={"pitch_range": "wider", "pitch_range_usual_st": 60.1}),
            payload([], not_compared=["pitch"]),
            payload([], not_compared=None),
            payload([], not_compared={"pitch": "unknown_reason"}),
            payload([], not_compared={"pauses": 1}),
            payload([], not_compared={"loudness": None}),
            payload([], unmeasured=True),
            payload([], unmeasured=False),
            payload([], unmeasured=-1),
            payload([], unmeasured=1001),
            payload([], unmeasured=1.5),
            payload([], unmeasured=1.0),
            payload([], unmeasured="2"),
            payload([], unmeasured=None),
        ]
        for raw in bad_cases:
            with self.subTest(raw=raw[:80]):
                with self.assertRaises(ValueError) as ctx:
                    manner.parse(raw, f"{secret} one two three a")
                msg = str(ctx.exception)
                self.assertNotIn(secret, msg)
                self.assertNotIn("\n", msg)
                self.assertLessEqual(len(msg), 100)

    def test_merge_flat_isolation_nested_cap_and_no_mutation(self):
        a = manner.parse(payload([{"text": "first", "pace": "slower", "stressed": ["first"], "confidence": "high"}]),
                         "first")
        b = manner.parse(payload([{"text": "second", "pitch": "higher", "confidence": "medium"}]), "second")
        self.assertIsNone(manner.merge([]))
        self.assertIsNone(manner.merge([None]))

        # Two plain manners merge flat as today.
        flat = manner.merge([None, a, None, b])
        self.assertEqual([p["text"] for p in flat["phrases"]], ["first", "second"])
        self.assertNotIn("parts", flat)

        # Single non-empty manner with extras returns a deep copy without wrapping in parts.
        rich = manner.parse(
            payload(
                [{"text": "first message here and a bit longer than forty characters in total",
                  "pace": "slower", "stressed": ["first"], "confidence": "high"}],
                turn={"pace": "slower", "pace_pct": -20},
                not_compared={"pitch": "learning"},
                unmeasured=1,
            ),
            "first message here and a bit longer than forty characters in total",
        )
        rich_before = copy.deepcopy(rich)
        single = manner.merge([None, rich, None])
        self.assertEqual(single, rich)
        self.assertNotIn("parts", single)
        single["turn"]["pace"] = "faster"
        single["phrases"][0]["stressed"].append("extra")
        self.assertEqual(rich, rich_before)

        # Merging a rich manner with a plain manner isolates shifts/comparisons in parts.
        m2 = manner.parse(payload([{"text": "second message", "loudness": "louder", "confidence": "high"}]),
                          "second message")
        m2_before = copy.deepcopy(m2)
        isolated = manner.merge([rich, m2])
        self.assertIn("parts", isolated)
        self.assertEqual(len(isolated["parts"]), 2)
        self.assertEqual([p["text"] for p in isolated["phrases"]],
                         [rich["phrases"][0]["text"], "second message"])
        self.assertNotIn("turn", isolated["parts"][1])
        self.assertNotIn("not_compared", isolated["parts"][1])
        self.assertNotIn("unmeasured", isolated["parts"][1])

        out = manner.lines(isolated).splitlines()
        # Whole-message line names first message (cut to 40 chars) and precedes only part 1's phrases/meta.
        self.assertTrue(out[0].startswith("- Whole message starting «first message here"))
        quoted_prefix = out[0].split("«", 1)[1].split("»", 1)[0]
        self.assertEqual(len(quoted_prefix), 40)
        self.assertTrue(quoted_prefix.endswith("…"))
        self.assertIn(": 20% slower than usual", out[0])
        self.assertTrue(out[1].startswith("- «first message here"))
        self.assertEqual(out[2], "- Not compared with their usual voice: pitch (not enough speech heard yet)")
        self.assertEqual(out[3], "- 1 other part could not be measured (noise or another sound)")
        self.assertEqual(out[4], "- «second message»: louder than usual")
        self.assertEqual(out[5], FINAL_LINE)

        # Nested merge flattens "parts", including merging a turn-only part (uses plain "Whole message:").
        t_only = manner.parse(payload([], turn={"loudness": "softer", "loudness_db": -5}), "quiet")
        nested = manner.merge([isolated, t_only])
        self.assertEqual(len(nested["parts"]), 3)
        self.assertTrue(all("parts" not in p for p in nested["parts"]))
        nested_lines = manner.lines(nested).splitlines()
        self.assertEqual(nested_lines[-2], "- Whole message: 5 dB softer than usual")
        self.assertEqual(nested_lines[-1], FINAL_LINE)

        # Merging a single already-merged dict preserves its parts and deep-copies.
        remerged = manner.merge([isolated])
        self.assertEqual(remerged, isolated)
        remerged["phrases"][0]["stressed"].append("mutated")
        self.assertNotIn("mutated", remerged["parts"][0]["phrases"][0]["stressed"])
        self.assertEqual(rich, rich_before)
        self.assertEqual(m2, m2_before)

        # Cap MAX_PHRASES applies to both top-level phrases and parts.
        p25_a = {"phrases": [{"text": f"a {i}", "pace": "slower", "confidence": "high"} for i in range(25)],
                 "turn": {"pace": "slower"}}
        p25_b = {"phrases": [{"text": f"b {i}", "pace": "faster", "confidence": "high"} for i in range(25)]}
        capped = manner.merge([p25_a, p25_b])
        self.assertEqual(len(capped["phrases"]), 40)
        self.assertEqual(sum(len(p["phrases"]) for p in capped["parts"]), 40)
        self.assertEqual(len(capped["parts"][0]["phrases"]), 25)
        self.assertEqual(len(capped["parts"][1]["phrases"]), 15)

    def test_lines_collapses_truncates_phrase_and_caps_at_2000_with_priority_and_worst_case(self):
        long_phrase = "word\n" + "a" * 150
        one = manner.lines({"phrases": [{"text": long_phrase, "pace": "slower", "confidence": "high"}]})
        one_lines = one.splitlines()
        self.assertEqual(len(one_lines), 2)
        self.assertEqual(one_lines[1], FINAL_LINE)
        quoted = one_lines[0].split("«", 1)[1].split("»", 1)[0]
        self.assertEqual(len(quoted), 120)
        self.assertTrue(quoted.endswith("…"))

        # Stage 1: low-priority (falling/level ending alone, no reads_as, no "?") drops earliest-first before others.
        stage1_phrases = [
            {"text": "falling question? " + "q" * 80, "ending": "falling", "confidence": "high"},
            {"text": "level reads " + "r" * 80, "ending": "level", "reads_as": "question", "confidence": "high"},
        ]
        for i in range(4):
            stage1_phrases.append({"text": f"important {i} " + "w" * 90, "pause_before_s": 1.2, "ending": "rising",
                                   "ending_st": 3.5, "pace": "slower", "pace_pct": -20, "confidence": "medium"})
        for i in range(8):
            stage1_phrases.append({"text": f"low tail {i} " + "f" * 90, "ending": "falling" if i % 2 == 0 else "level",
                                   "ending_st": -1.5, "confidence": "high"})
        mixed = {
            "phrases": stage1_phrases,
            "turn": {"pace": "slower", "pace_pct": -15},
            "not_compared": {"pitch": "learning"},
        }
        mixed_before = copy.deepcopy(mixed)
        rendered = manner.lines(mixed)
        self.assertEqual(mixed, mixed_before)                                        # lines never mutates input
        self.assertLessEqual(len(rendered), 2000)
        out = rendered.splitlines()
        self.assertTrue(out[0].startswith("- Whole message:"))
        self.assertIn("- Not compared with their usual voice: pitch (not enough speech heard yet)", out)
        self.assertEqual(out[-1], FINAL_LINE)
        self.assertRegex(out[-2], r"^- \d+ more phrases? left out$")
        # Earlier high-priority phrases (including falling with "?" and level with reads_as) survive while later
        # low-priority phrases are dropped earliest-first.
        self.assertIn("falling question?", rendered)
        self.assertIn("level reads", rendered)
        self.assertIn("important 0", rendered)
        self.assertNotIn("low tail 0", rendered)

        # Stage 2: when high-priority phrases alone exceed 2000, earliest remaining phrases are dropped.
        many_high = {
            "phrases": [
                {"text": f"important {i} " + "w" * 90, "pause_before_s": 1.2, "ending": "rising",
                 "ending_st": 3.5, "pace": "slower", "pace_pct": -20, "confidence": "medium"}
                for i in range(15)
            ],
            "turn": {"pace": "slower", "pace_pct": -15},
            "not_compared": {"pitch": "learning"},
        }
        high_out = manner.lines(many_high)
        self.assertLessEqual(len(high_out), 2000)
        high_lines = high_out.splitlines()
        self.assertEqual(high_lines[0], "- Whole message: 15% slower than usual")
        self.assertEqual(high_lines[-3], "- Not compared with their usual voice: pitch (not enough speech heard yet)")
        self.assertRegex(high_lines[-2], r"^- \d+ more phrases? left out$")
        self.assertEqual(high_lines[-1], FINAL_LINE)
        self.assertNotIn("important 0", high_out)
        self.assertIn("important 14", high_out)

        # Worst case: 40 long phrases in 40 parts, each with full turn, not_compared, and unmeasured.
        parts = []
        for i in range(40):
            parts.append({
                "phrases": [{
                    "text": f"part {i:02d} phrase " + "x" * 110,
                    "pause_before_s": 1.4,
                    "ending": "rising",
                    "ending_st": 4.0,
                    "pitch": "higher",
                    "pitch_st": 3.0,
                    "loudness": "louder",
                    "loudness_db": 6,
                    "pace": "slower",
                    "pace_pct": -20,
                    "reads_as": "question",
                    "reads_as_confidence": "medium",
                    "confidence": "medium",
                }],
                "turn": {
                    "pace": "slower", "pace_pct": -20,
                    "pitch": "higher", "pitch_st": 3.0,
                    "loudness": "louder", "loudness_db": 6,
                    "pitch_range": "wider", "pitch_range_st": 9.0, "pitch_range_usual_st": 5.0,
                },
                "not_compared": {
                    "loudness": "input_changed",
                    "pitch": "learning",
                    "pace": "learning",
                    "pauses": "unmeasured",
                },
                "unmeasured": 3,
            })
        merged_worst = manner.merge(parts)
        self.assertEqual(len(merged_worst["parts"]), 40)
        worst_out = manner.lines(merged_worst)
        self.assertLessEqual(len(worst_out), 2000)
        worst_lines = worst_out.splitlines()
        self.assertEqual(worst_lines[-1], FINAL_LINE)
        self.assertEqual(worst_lines[-2], "- 40 more phrases left out")
        # Earliest parts dropped, latest part kept, no line cut mid-way.
        self.assertNotIn("part 00", worst_out)
        self.assertIn("part 39", worst_out)
        for line in worst_lines[:-1]:
            self.assertTrue(line.startswith("- "))
            self.assertFalse(line.endswith("…"))                                     # never cut mid-line


if __name__ == "__main__":
    unittest.main()
