"""What was added to the day's episodes is all that is read again, and nothing a search finds changes for it.

Bug (2026-12-26): a spoken answer waited for memory: each reply or cycle appended to the day's episode file, and the
next search read all of it again (16 MB: 2 s), then compared the message with 66,000 memories one by one in Python
(1.5 s).
"""
from __future__ import annotations

import contextlib
import io
import json
import math
import random
import sys
import tempfile
import unittest
from array import array
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from supervisor.tests.test_memory import concept_vector, memory

from shaft import corrections, surprises   # noqa: E402  (test_memory puts the template on the path)

NOW = datetime(2026, 12, 2, 12)


def talk(i: int) -> dict:
    return {"kind": "talk", "ts": f"2026-12-01T10:{i:02}:00", "role": "user", "content": f"rain and roses {i} è"}


def live(i: int) -> dict:
    return {"kind": "live", "ts": f"2026-12-01T11:{i:02}:00", "intent": {"goal": f"water {i}"}, "tools": [],
            "finish": {"surprises": [{"expected": "dry", "observed": f"wet {i}", "so_what": "less water"}]}}


class AppendedEpisodesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.day = self.root / "memory" / "episodes" / "2026-12-01.jsonl"
        self.day.parent.mkdir(parents=True)
        self.write([talk(0), live(0), talk(1)], "w")
        self.forget()
        self.addCleanup(self.forget)
        for patch in (mock.patch.object(memory.clock, "now", return_value=NOW),
                      mock.patch.object(memory, "_embed", side_effect=lambda texts, query: [concept_vector(t) for t in texts])):
            patch.start()
            self.addCleanup(patch.stop)

    def forget(self):
        """A new process."""
        memory._corpus_root, memory._snapshot, memory._ranked = None, (), None
        for cache in (memory._files, surprises._SLIM, surprises._PARSED):
            cache.clear()

    def write(self, records, mode="a", end="\n"):
        with self.day.open(mode) as f:
            f.write("\n".join(json.dumps(r, ensure_ascii=False) for r in records) + end)

    def afresh(self):
        """What a process with nothing kept, and no shard, makes of the same files."""
        names = [n for n in vars(memory) if n.startswith(("_corpus_root", "_surprise_", "_correction_", "_snapshot", "_lexical"))]
        kept, files = {n: getattr(memory, n) for n in names}, dict(memory._files)
        self.forget()
        memory._lexical_docs = memory._lexical = memory._surprise_expiry = memory._surprise_folded = None
        with mock.patch.object(memory, "_atomic_write", side_effect=OSError), \
                mock.patch.object(memory, "CORPUS_CACHE", Path(".tmp/none")):
            docs = memory.corpus(self.root)
            found = memory._bm25(docs, "rain wet water")
        memory._files.clear()
        memory._files.update(files)
        for name, value in kept.items():
            setattr(memory, name, value)
        return docs, found

    def check(self):
        docs = memory.corpus(self.root)
        found = memory._bm25(docs, "rain wet water")
        self.assertEqual((docs, found), self.afresh())
        return docs

    def test_only_what_was_added_is_parsed_and_the_result_is_the_same(self):
        self.check()
        for added in ([talk(2)], [live(1), talk(3)], [live(2)]):
            self.write(added)
            with mock.patch.object(memory, "_episode_rows", side_effect=memory._episode_rows) as parsed:
                memory.corpus(self.root)
            self.assertEqual(parsed.call_args.args[0].count(b"\n"), len(added))
            docs = self.check()
        self.assertTrue(any("wet 2" in text for source, text in docs if source.startswith("surprise")))

    def test_a_line_still_being_written_and_its_rest_are_both_read(self):
        self.check()
        whole = json.dumps(talk(4))
        with self.day.open("a") as f:
            f.write(whole[:30])
        self.check()
        with self.day.open("a") as f:
            f.write(whole[30:] + "\n")
        self.assertTrue(any("roses 4" in text for _, text in self.check()))
        self.write([talk(5)])
        self.assertTrue(any("roses 5" in text for _, text in self.check()))

    def test_a_file_rewritten_longer_is_read_whole(self):
        self.check()
        self.write([talk(7), talk(8), talk(9), live(3), live(4)], "w")
        docs = self.check()
        self.assertFalse(any("roses 0" in text for _, text in docs))

    def test_a_new_verdict_reaches_every_cycle(self):
        self.check()
        (self.root / memory.VERDICTS).write_text(json.dumps({"episode_ts": live(0)["ts"], "criterion_met": "yes"}) + "\n")
        self.write([talk(6)])
        self.assertTrue(any("criterion met yes" in text for _, text in self.check()))

    def test_a_line_added_while_a_new_verdict_is_read_is_not_lost(self):
        """The file grew after its stat and before it was read, in the search that also found a new verdict."""
        self.check()
        (self.root / memory.VERDICTS).write_text(json.dumps({"episode_ts": live(0)["ts"], "criterion_met": "yes"}) + "\n")
        read = Path.read_bytes

        def grown(path):
            if path == self.day.resolve():
                self.write([talk(6)])
            return read(path)
        with mock.patch.object(Path, "read_bytes", grown):
            memory.corpus(self.root)
        self.assertTrue(any("roses 6" in text for _, text in self.check()))

    def test_a_new_process_goes_on_from_an_older_shard(self):
        self.check()
        shard = next((self.root / memory.CORPUS_CACHE).iterdir()).read_bytes()
        self.write([talk(2), live(5)])
        self.check()
        self.assertEqual(next((self.root / memory.CORPUS_CACHE).iterdir()).read_bytes(), shard)   # a few bytes: not yet
        self.forget()
        with mock.patch.object(memory, "_episode_rows", side_effect=memory._episode_rows) as parsed:
            memory.corpus(self.root)
        self.assertEqual(parsed.call_args.args[0].count(b"\n"), 2)
        self.check()

    def test_a_search_stopped_anywhere_leaves_the_next_one_right(self):
        """The voice process goes on after a turn is interrupted: at every line of the corpus code in turn."""
        opened = datetime.fromisoformat(live(0)["ts"])
        code = {memory.corpus.__code__, memory._more_words.__code__}
        ledger = self.root / corrections.FILE
        ledger.parent.mkdir(parents=True, exist_ok=True)
        stopped, at = True, 0
        while stopped:
            ledger.unlink(missing_ok=True)
            memory.clock.now.return_value = opened + timedelta(days=7, minutes=-1)
            self.write([talk(0), live(0), talk(1)], "w")
            self.forget()
            memory.corpus(self.root)
            self.write([talk(2), live(1)])
            ledger.write_text("not json\n")
            memory.clock.now.return_value = opened + timedelta(days=7, minutes=1)
            at, stopped, seen = at + 1, False, 0

            def trace(frame, event, arg):
                nonlocal stopped, seen
                if frame.f_code not in code:
                    return None
                if event == "line":
                    seen += 1
                    if seen == at:
                        stopped = True
                        raise KeyboardInterrupt
                return trace
            sys.settrace(trace)
            try:
                memory.corpus(self.root)
            except KeyboardInterrupt:
                pass
            finally:
                sys.settrace(None)
            ledger.unlink()                                # everything as before the search that was stopped
            memory.clock.now.return_value = opened + timedelta(days=7, minutes=-1)
            self.write([talk(3)])
            self.check()
        self.assertGreater(at, 60)

    def test_a_history_read_stopped_anywhere_leaves_the_next_one_right(self):
        def read():
            with surprises.parsed_once(keep=True):
                return surprises.episodes(self.root)
        stopped, at = True, 0
        while stopped:
            self.write([talk(0), live(0)], "w")
            surprises._SLIM.clear()
            read()
            self.write([talk(2)])
            at, stopped, seen = at + 1, False, 0

            def trace(frame, event, arg):
                nonlocal stopped, seen
                if frame.f_code is not surprises._day.__code__:
                    return None
                if event == "line":
                    seen += 1
                    if seen == at:
                        stopped = True
                        raise KeyboardInterrupt
                return trace
            sys.settrace(trace)
            try:
                read()
            except KeyboardInterrupt:
                pass
            finally:
                sys.settrace(None)
            self.write([talk(3)])
            self.assertEqual([r["ts"][11:16] for r in read()], ["10:00", "11:00", "10:02", "10:03"], at)
        self.assertGreater(at, 10)

    def test_a_shard_written_again_past_the_step_is_right(self):
        with mock.patch.object(memory, "SHARD_STEP", 1):
            self.check()
            self.write([talk(2), live(1)])
            self.check()
        self.forget()
        with mock.patch.object(memory, "_episode_rows", side_effect=AssertionError("the shard is up to date")):
            memory.corpus(self.root)
        self.check()

    def test_the_clock_going_back_opens_an_expired_surprise_again(self):
        at = datetime.fromisoformat(live(0)["ts"])
        memory.clock.now.return_value = at + timedelta(days=7, minutes=1)
        self.assertTrue(any("expired" in text for source, text in memory.corpus(self.root) if source.startswith("surprise")))
        memory.clock.now.return_value = at + timedelta(days=7, minutes=-1)
        self.check()                                       # nothing written: the kept answer must not be given
        memory.clock.now.return_value = at + timedelta(days=7, minutes=1)
        self.check()
        memory.clock.now.return_value = at + timedelta(days=7, minutes=-1)
        self.write([talk(2)])
        self.check()

    def test_the_prompts_history_reads_only_what_was_added(self):
        def read():
            with surprises.parsed_once(keep=True):
                return surprises.episodes(self.root)
        read()
        for added in ([talk(2)], [live(1), talk(3)]):
            self.write(added)
            with mock.patch.object(surprises.json, "loads", side_effect=json.loads) as loads:
                kept = read()
            self.assertEqual(loads.call_count, len(added))
            surprises._SLIM.clear()
            self.assertEqual(kept, read())
        self.write([talk(8)], "w")
        self.assertEqual([r["content"][:14] for r in read()], ["rain and roses"])

    def test_the_fold_expires_and_caps_as_before(self):
        eps = [{**live(i % 60), "ts": f"2026-11-{1 + i // 4:02}T{6 * (i % 4):02}:00:00"} for i in range(80)]
        items = list(surprises.fold(eps, datetime(2026, 11, 21)).values())
        self.assertEqual(len(items), 80)
        self.assertEqual([it["status"] for it in items], ["expired"] * 72 + ["open"] * 8)
        self.assertEqual({it["reason"] for it in items[:72]}, {"cap"})
        self.assertEqual({it["reason"] for it in surprises.fold(eps, NOW).values() if it["status"] == "expired"}, {"cap", "age"})


class NativeScoresTest(unittest.TestCase):
    def test_the_order_is_that_of_the_exact_products_to_the_last(self):
        """To the last, not only the best 50: corrections are ranked among themselves, wherever they stand."""
        if sys.platform == "darwin":
            self.assertIsNotNone(memory._sdot)
        rnd = random.Random(3)
        vecs = [array("f", [rnd.gauss(0, 0.03) for _ in range(64)]) for _ in range(1500)]
        vecs += vecs[:20]          # equal memories: the tie is decided as before
        qv = [rnd.gauss(0, 0.03) for _ in range(64)]
        docs = [("note", str(i)) for i in range(len(vecs))]
        with mock.patch.object(memory, "_query_vector", return_value=qv), \
                mock.patch.object(memory, "_vectors", return_value=vecs), contextlib.redirect_stderr(io.StringIO()):
            native = memory._semantic(Path("."), docs, "q", len(docs))
            with mock.patch.object(memory, "_sdot", None):
                exact = memory._semantic(Path("."), docs, "q", len(docs))
        self.assertEqual(native, exact)

    def test_a_query_finer_than_float32_keeps_its_order(self):
        x = 0.599999995
        qv = [x, math.sqrt(1 - x * x), 0.0]
        a, b = memory._scores(qv, [array("f", [1, 0, 0]), array("f", [0, .75, math.sqrt(7) / 4])])
        self.assertLess(a[0], b[0])

    def test_vectors_of_another_length_are_never_read_past_their_end(self):
        qv = [0.5] * 64
        vecs = [array("f", [0.5] * 64), array("f", [0.5] * 8)]
        self.assertEqual(memory._scores(qv, vecs), [(16.0, 0), (2.0, 1)])


if __name__ == "__main__":
    unittest.main()
