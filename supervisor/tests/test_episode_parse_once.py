"""Episodes are parsed once per file revision, and every reader still sees the latest history.

Bug (voice in the car, 2026-12-01): a voice conversation's first reply waited ~15 s before the model was asked. Building
the prompt read the whole episode history at least five times (projects, surprises, commitments, the prompt's
fingerprint, unwritten conversations); on 279 MB of episodes each pass cost ~1.7 s. Nothing is kept outside a prompt
build: the parsed history is ~1.4 GB of memory for that history, and a warm voice process waits between replies.
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "template"))
from shaft import recovery, surprises
from shaft.state import State


def _config(root: Path):
    from shaft import config
    return config.load(root, {"LLM_BASE_URL": "http://127.0.0.1:9", "LLM_MODEL": "test"})


class EpisodeParseOnceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.days = self.root / "memory" / "episodes"
        self.days.mkdir(parents=True)
        self.write("2026-11-30", [{"kind": "live", "ts": "2026-11-30T10:00:00"}])
        self.write("2026-12-01", [{"kind": "talk", "talk_id": "t1", "role": "user", "content": "ciao", "ts": "2026-12-01T19:11:24"},
                                  {"kind": "talk", "talk_id": "t1", "role": "assistant", "content": "ciao!", "ts": "2026-12-01T19:11:45"}])

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, day, records, mode="w"):
        with open(self.days / f"{day}.jsonl", mode) as f:
            for rec in records:
                f.write(json.dumps(rec) + "\n")

    def test_unchanged_files_are_parsed_once_across_readers(self):
        real = json.loads
        with mock.patch.object(surprises.json, "loads", side_effect=real) as loads, surprises.parsed_once():
            first = surprises.episodes(self.root)
            parsed = loads.call_count
            surprises.episodes(self.root)
            recovery.orphan_talks(State(self.root), include_open=True)
            surprises.episodes(self.root)
        self.assertEqual(len(first), 3)
        self.assertEqual(parsed, 3)
        self.assertEqual(loads.call_count, parsed, "unchanged episode files were parsed again")

    def test_nothing_is_kept_after_the_prompt_is_built(self):
        with surprises.parsed_once():
            with surprises.parsed_once():
                surprises.episodes(self.root)
            self.assertTrue(surprises._PARSED, "the inner block must not drop what the outer one still uses")
        self.assertEqual(surprises._PARSED, {})
        surprises.episodes(self.root)
        self.assertEqual(surprises._PARSED, {})

    def test_the_answer_parses_the_history_once(self):
        from shaft import prompts
        from supervisor.tests.test_episode_parse_once import _config
        real = json.loads
        cfg = _config(self.root)
        with mock.patch.object(surprises.json, "loads", side_effect=real) as loads, surprises.parsed_once():
            prompts.system_prompt(State(self.root), cfg, "mode", "tools")
            prompts.sources(State(self.root), cfg, __import__("datetime").datetime.now())
            recovery.unwritten_context(State(self.root), "Op")
        self.assertEqual(loads.call_count, 3, "the prompt, its fingerprint and unwritten talks parsed the history again")
        with mock.patch.object(surprises.json, "loads", side_effect=real) as loads:
            prompts.system_prompt(State(self.root), cfg, "mode", "tools")   # a live cycle's, outside talk
        self.assertEqual(loads.call_count, 3, "the system prompt parsed the history more than once")

    def test_a_stop_inside_the_block_never_leaves_it_on(self):
        with self.assertRaises(KeyboardInterrupt), surprises.parsed_once():
            surprises.episodes(self.root)
            raise KeyboardInterrupt
        self.assertEqual((surprises._REUSING, surprises._PARSED), (0, {}))

    def test_a_reply_parses_each_day_once(self):
        """Through talk.answer itself: the prompt, its fingerprint, the unwritten talks and recall's own read."""
        import io, os
        from shaft import talk
        from shaft.llm import Client
        from supervisor.tests.fakellm import FakeLLM
        cfg = _config(self.root)
        fake = FakeLLM([{"content": "Ciao."}])
        self.addCleanup(fake.close)
        client = Client(fake.url, "m", "", 30, self.root / "usage.jsonl")
        parsed = []
        real = surprises._day

        def day(path):
            if surprises._PARSED.get(path, (None,))[0] != (path.stat().st_size, path.stat().st_mtime_ns):
                parsed.append(path.name)
            return real(path)

        with mock.patch.dict(os.environ, {"SHAFT_ROOT": str(self.root)}, clear=True), \
             mock.patch.object(surprises, "_day", side_effect=day), \
             mock.patch("sys.stdout", new_callable=io.StringIO), mock.patch("sys.stderr", new_callable=io.StringIO):
            talk.answer(cfg, State(self.root), client, {"talk_id": "t9", "client": "Test", "voice": True,
                                                         "messages": [{"role": "user", "content": "ciao"}]})
        self.assertEqual(parsed.count("2026-11-30.jsonl"), 1, f"an unchanged day was parsed again: {parsed}")
        self.assertEqual((surprises._REUSING, surprises._PARSED), (0, {}))

    def test_an_appended_episode_is_seen(self):
        self.enterContext(surprises.parsed_once())
        surprises.episodes(self.root)
        State(self.root).append_episode({"kind": "talk", "talk_id": "t2", "role": "user", "content": "di nuovo"})
        self.assertIn("di nuovo", [e.get("content") for e in surprises.episodes(self.root)])
        talks = dict(recovery.orphan_talks(State(self.root), include_open=True))
        self.assertIn("t1", talks)

    def test_a_removed_day_is_forgotten(self):
        self.enterContext(surprises.parsed_once())
        surprises.episodes(self.root)
        (self.days / "2026-11-30.jsonl").unlink()
        self.assertEqual([e.get("kind") for e in surprises.episodes(self.root)], ["talk", "talk"])

    def test_a_caller_changing_an_episode_changes_nobody_elses(self):
        self.enterContext(surprises.parsed_once())
        surprises.episodes(self.root)[0]["kind"] = "changed"
        self.assertEqual(surprises.episodes(self.root)[0]["kind"], "live")

    def test_bug200_a_cycle_prepares_with_one_parse_and_keeps_none_for_its_work(self):
        """A reply that comes before a cycle's first model call starts its preparation again, and that preparation read
        the whole history sixteen times: on a busy Mac the work promised in the chat never began (2026-12-11)."""
        from shaft import agent, live
        from shaft.llm import Client
        cfg = _config(self.root)
        parsed, kept = [], []
        real = surprises._day

        def day(path):
            if surprises._PARSED.get(path, (None,))[0] != (path.stat().st_size, path.stat().st_mtime_ns):
                parsed.append(path.name)
            return real(path)

        def stop(*args, **kwargs):
            kept.append(dict(surprises._PARSED))
            raise KeyboardInterrupt   # the first model call: the preparation is over

        with mock.patch.object(surprises, "_day", side_effect=day), mock.patch.object(agent, "run", side_effect=stop), \
                self.assertRaises(KeyboardInterrupt):
            live.run(cfg, State(self.root), Client("http://127.0.0.1:9", "m", "", 1, self.root / "usage.jsonl"))
        self.assertEqual(parsed.count("2026-11-30.jsonl"), 1, f"an unchanged day was parsed again: {parsed}")
        self.assertEqual(kept, [{}], "the parsed history stayed in memory for the whole cycle")


class WordSearchTest(unittest.TestCase):
    def test_bug200_word_ranking_is_the_one_every_file_gave_for_every_word(self):
        """The ranking is kept while each file is asked only for the words it holds."""
        import math
        import random
        from shaft import memory
        rng = random.Random(200)
        words = [f"term{i}" for i in range(60)]
        docs = [(f"d{i}", " ".join(rng.choices(words, k=rng.randint(1, 40)))) for i in range(120)]
        shards = [docs[:50], docs[50:51], docs[51:]]
        self.addCleanup(setattr, memory, "_lexical", memory._lexical)
        self.addCleanup(setattr, memory, "_lexical_docs", memory._lexical_docs)
        memory._lexical_docs, memory._lexical = docs, [memory._word_index(shard) for shard in shards]
        for size in (1, 3, 200):
            query = " ".join(rng.choices([*words, "absent"], k=size))
            tokens = [memory._tokens(text) for _, text in docs]
            avg = sum(map(len, tokens)) / len(docs)
            scores = [0.0] * len(docs)
            for w in memory._tokens(query):
                df = sum(w in t for t in tokens)
                for i, t in enumerate(tokens):
                    if tf := t.count(w):
                        scores[i] += (math.log(1 + (len(docs) - df + 0.5) / (df + 0.5)) * tf * 2.5
                                      / (tf + 1.5 * (0.25 + 0.75 * len(t) / avg)))
            got = memory._bm25(docs, query)
            self.assertEqual(set(got), {i for i, score in enumerate(scores) if score})
            for before, after in zip(got, got[1:]):
                self.assertGreaterEqual(scores[before] + 1e-9, scores[after])


if __name__ == "__main__":
    unittest.main()
