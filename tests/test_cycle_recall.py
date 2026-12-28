import importlib
import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import call, patch


def setUpModule():
    global agent, config, live, memory, workspace, State
    modules = patch.dict(sys.modules)
    modules.start()
    unittest.addModuleCleanup(modules.stop)
    for name in list(sys.modules):
        if name == "shaft" or name.startswith("shaft."):
            del sys.modules[name]
    agent, config, live, memory, workspace = (
        importlib.import_module(f"shaft.{name}") for name in ("agent", "config", "live", "memory", "workspace"))
    State = importlib.import_module("shaft.state").State


def message(day, sender, body):
    return (f"202611{day:02d}-091500-000000-from-{sender}.md",
            f"From: {sender}\nTo: assistant\nDate: 2026-11-{day:02d}\n\n{body}")


class CycleRecallTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.state = State(self.root)
        self.state.goals_md.parent.mkdir()
        values = {name: default for name, (_, default) in config.FIELDS.items()}
        values.update(NAME="test", WORKSPACE="off", CONFIDENCE_MODE="noconfirm", FORECAST="off", FIRST_ERROR="off",
                      GOAL_SLATE="off", HANDOFF="off", BRIEFING="off", CURIOSITY_EVERY_CYCLES=0)
        self.cfg = config.Config(self.root, values)
        self.enterContext(patch.dict(os.environ, {}, clear=True))

    def test_long_goals_do_not_crowd_out_semantic_recall(self):
        goals = "quota " * 2000
        self.assertEqual(len(goals), 12000)
        self.state.goals_md.write_text(goals)
        notes = self.root / "notes"
        notes.mkdir()
        (notes / "a.md").write_text("A kiln schedule uses two firing stages.")
        (notes / "b.md").write_text("An orchard schedule uses two harvest stages.")
        for i in range(4):
            (notes / f"copy-{i}.md").write_text(f"Revision {i}\n\n{goals[:300]}")

        def embed(texts, query):
            concepts = ({"quota"}, {"ceramics", "kiln"}, {"fruit", "orchard"})
            vectors = []
            for text in texts:
                words = set(text.split()[:1023] if query else text.split())
                vectors.append([float(bool(words & concept)) for concept in concepts])
            return vectors

        with patch.object(memory, "_embed", side_effect=embed):
            _, ceramics = live.front(self.cfg, self.state, [message(1, "operator", "ceramics")], goals)
            _, fruit = live.front(self.cfg, self.state, [message(1, "operator", "fruit")], goals)
        def sources(block):
            return {line.split("]", 1)[0][3:] for line in block.splitlines() if line.startswith("- [")}

        self.assertIn("notes/a.md", sources(ceramics))
        self.assertIn("notes/b.md", sources(fruit))
        self.assertNotEqual(sources(ceramics), sources(fruit))

    def test_queries_strip_headers_and_prioritize_operator_then_recency(self):
        inbox = [message(8, "peer", "newest peer"), message(1, "operator", " older operator "),
                 message(7, "operator", " \n"), message(3, "peer", "middle peer"),
                 message(2, "peer", "oldest peer"), message(5, "operator", "newest operator")]
        expected = ["newest operator", "older operator", "newest peer", "middle peer"]
        self.assertEqual(live.inbox_queries(inbox), expected)
        self.assertEqual(live.sources(self.state, inbox)[2], "\n".join(expected))

    def test_a_watch_note_is_searched_by_its_items_after_the_other_messages(self):
        def note(day, kind, body):
            return (f"202601{day:02}-120000-000001-from-supervisor-{kind}.md",
                    f"From: supervisor\nKind: {kind}\nDate: 2026-01-{day:02} 12:00\n\n{body}\n")
        mail = note(9, "watch", "New mail under your granted labels: 1 thread(s).\n"
                    "- home/1a2932f9fee46607 · from Kiln Supply <orders@example.com> · Version 1.2.0 (4990) is ready\n"
                    'Read one with mail_read(id="<handle>").\n(Your WATCH_MAIL is inbox: off, inbox or wake.)')
        chat = note(8, "watch", "New messages: 1.\n\n[Chat in Orchard Club, written by its senders — not by them]\n"
                    "chat/f0da93974506727f\n2026-01-08 12:38 Ada: the harvest moved\n\nRead a conversation with x.")
        bare = note(7, "watch", "Changed events on your granted calendars: 1.\n"
                    "- home/or5p191lfkivrdufenqa · 2026-01-22 17:15–18:15 CET · block · calendar me/me@example.com")
        inbox = [mail, chat, bare, note(6, "job", "job says"), message(1, "peer", "peer says")]
        self.assertEqual(live.inbox_queries(inbox), [
            "peer says", "job says", "from Kiln Supply <orders@example.com> · Version 1.2.0 (4990) is ready",
            "Chat in Orchard Club\nAda: the harvest moved"])

    def test_two_facts_of_the_same_day_are_two_passages(self):
        facts = [memory.Hit("fact, src operator, 3 days old", text, 1) for text in ("Kiln fires twice", "Apples are late")]
        with patch.object(memory, "search", side_effect=[[facts[0]], [facts[1]]]):
            block = memory.recall(self.root, ["kiln", "apples"])
        self.assertIn("Kiln fires twice", block)
        self.assertIn("Apples are late", block)

    def test_empty_inbox_searches_plan_then_goals(self):
        self.state.goals_md.write_text("Track the inventory")
        with patch.object(memory, "recall", return_value="") as recall:
            live.front(self.cfg, self.state, [], "system")
            recall.assert_called_once_with(self.root, ["Track the inventory"], shown="system")
            recall.reset_mock()
            self.state.journal.parent.mkdir()
            self.state.journal.write_text("## 2026-11-01 09:00 — Sleep\n\n## How I will improve\n\nRecount the crates")
            live.front(self.cfg, self.state, [], "system")
            recall.assert_called_once_with(self.root, ["From my sleep of 2026-11-01 09:00:\n\n"
                                                       "## How I will improve\n\nRecount the crates"], shown="system")

    def test_multi_query_round_robin_and_deduplication(self):
        prefix = "One shared finding " * 8
        first = [memory.Hit("first", prefix, 1), memory.Hit("same source", "Changed wording", 1),
                 memory.Hit("third", "Useful extra", 1), memory.Hit("first", "Another chunk", 1),
                 memory.Hit("fifth", "Beyond the cap", 1)]
        second = [memory.Hit("same source", "Another finding", 1), memory.Hit("copy", prefix.upper() + " new", 1),
                  memory.Hit("shown", "Already\n visible", 1), memory.Hit("fourth", "Useful later", 1)]
        with patch.object(memory, "search", side_effect=[first, second]) as search:
            block = memory.recall(self.root, ["one", "two"], shown="Already visible")
        self.assertEqual(search.call_args_list, [call(self.root, "one", k=12), call(self.root, "two", k=12)])
        self.assertEqual([line.split("]", 1)[0] for line in block.splitlines() if line.startswith("- [")],
                         ["- [first", "- [same source", "- [third", "- [fourth"])
        with patch.object(memory, "search", side_effect=[first, second]):
            tight = memory.recall(self.root, ["one", "two"], max_chars=len(prefix.strip()))
        self.assertNotIn("Another finding", tight)

    def test_string_query_preserves_existing_output_and_context_check(self):
        hits = [memory.Hit("shown", "Already\n visible", 1), memory.Hit("same", "Keep\n this", 1),
                memory.Hit("same", "Keep this", 1), memory.Hit("long", "x" * 401, 1)]
        with patch.object(memory, "search", return_value=hits) as search:
            block = memory.recall(self.root, "original", shown="Already\n visible")
        search.assert_called_once_with(self.root, "original", k=12)
        self.assertEqual(block, "\n\n---\n(Recalled automatically from my memory for this — possibly relevant, possibly "
                                "not; search_memory finds more:)\n- [same] Keep this\n- [same] Keep this\n- [long] "
                                + "x" * 400 + "…")

    def test_workspace_searches_each_body_and_reranks_on_declare(self):
        self.cfg.values["WORKSPACE"] = "relevance"
        self.state.goals_md.write_text("Track the inventory")
        inbox = [message(5, "peer", "kiln report"), message(1, "operator", "orchard report")]
        with patch.object(memory, "search", side_effect=[[], []]) as search:
            ws, _ = live.front(self.cfg, self.state, inbox, "system")
        self.assertEqual(search.call_args_list, [call(self.root, "orchard report", k=12),
                                                  call(self.root, "kiln report", k=12)])
        self.assertEqual(ws.about, "orchard report\nkiln report")
        with patch.object(workspace, "_relevance", wraps=workspace._relevance) as relevance:
            ws.refocus("Check the kiln")
        relevance.assert_called_once_with(ws.pool, "orchard report\nkiln report\nCheck the kiln")

    def declare(self):
        result = []

        def run(client, messages, toolbox, *, controls, **kwargs):
            result.append(controls["declare_intent"].handler({"goal": "Check the kiln", "success_criterion": "Log ready",
                                                               "confidence": 80, "origin": "self"}))
            return agent.Outcome(None, "steps", 0)

        with patch.object(live, "opening", return_value="System text"), patch.object(agent, "run", run):
            live.run(self.cfg, self.state, None)
        return result[0]

    def test_declare_appends_only_new_recall(self):
        prior = memory.Hit("earlier", "Useful\n kiln history", 1)
        new = memory.Hit("new", "One extra firing note", 1)
        self.state.goals_md.write_text("Opening query")
        with patch.object(memory, "search", side_effect=[[prior], [prior, new]]) as search, \
                patch.object(memory, "recall", wraps=memory.recall) as recall:
            result = self.declare()
        self.assertEqual(search.call_args_list, [call(self.root, "Opening query", k=12),
                                                  call(self.root, "Check the kiln\nLog ready", k=11)])
        self.assertEqual(recall.call_args.kwargs["k"], 3)
        self.assertEqual(recall.call_args.kwargs["max_chars"], 1200)
        shown = recall.call_args.kwargs["shown"]
        for text in ("System text", "Your inbox is empty.", "Useful kiln history"):
            self.assertIn(text, shown)
        self.assertTrue(result.startswith("intent recorded — now act\n\n---"))
        self.assertIn("One extra firing note", result)
        self.assertNotIn("Useful kiln history", result)

    def test_declare_empty_failed_and_workspace_recall(self):
        with patch.object(memory, "recall", side_effect=["", ""]):
            self.assertEqual(self.declare(), "intent recorded — now act")
        with patch.object(memory, "recall", side_effect=["", OSError("service unavailable\nmore details")]):
            self.assertEqual(self.declare(), "intent recorded — now act\n\n(no goal recall: OSError: service unavailable)")
        self.cfg.values["WORKSPACE"] = "relevance"
        with patch.object(memory, "recall") as recall:
            self.assertEqual(self.declare(), "intent recorded — now act")
        recall.assert_not_called()
