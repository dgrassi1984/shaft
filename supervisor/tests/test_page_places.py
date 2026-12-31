"""Where a comment on an artifact page's text is after the page changed (supervisor/page_places.py): told by the text the
app says the page shows, certain only when the text around it proves it, and otherwise said to be near or not known."""
from __future__ import annotations

import json
import random
import subprocess
import unittest

from supervisor import artifacts, comment_place, doc_comments, page_places, web_md
from supervisor.tests import test_app_api
from supervisor.tests.node_helpers import NODE, NODE_TIMEOUT_S, requires_node

BOARD = "notes/artifacts/board/"


def drawn(markdown: str) -> tuple[str, list]:
    """What a page with this text tells: UTF-16 offsets, as its script counts them."""
    text, marks = web_md.anchor_text(markdown)
    return text, [[len(text[:at].encode("utf-16-le")) // 2, kind] for at, kind in marks]


def picked(markdown: str, exact: str, nth: int = 0) -> dict:
    text, at = drawn(markdown)[0], -1
    for _ in range(nth + 1):
        at = text.index(exact, at + 1)
    anchor = {"exact": exact, "prefix": text[max(0, at - 32):at], "suffix": text[at + len(exact):at + len(exact) + 32],
              "start": len(text[:at].encode("utf-16-le")) // 2}
    return {**anchor, "times": len(page_places._passages(comment_place.shown_page(text, []), anchor))}


def before(anchor: dict) -> dict:
    """As the apps sent it until now."""
    return {**{k: v for k, v in anchor.items() if k != "times"}, "start": 0}


class PagePlacesTest(test_app_api.AppTest):
    def setUp(self):
        super().setUp()
        self.addCleanup(artifacts._cache.clear)
        self.dir = self.inst / "wisp" / "notes" / "artifacts" / "board"
        self.dir.mkdir(parents=True)
        self.pids = 0
        self.edit(1)

    def edit(self, n: int) -> str:
        """A new version of the page. What it shows is told apart: its script draws it."""
        (self.dir / "index.html").write_text(f"<title>Board</title><script>draw({n})</script>")
        return self.version()

    def version(self) -> str:
        return artifacts.summary("wisp", "board")["version"]

    def comment(self, anchor: dict, sha: str | None = None) -> str:
        self.pids += 1
        r = self.api("/app/v1/docs/wisp/comment", "POST", {
            "pid": f"p-{self.pids:016x}", "doc": BOARD, "sha": sha or self.version(), "text": "Why?", "send": "",
            "anchor": anchor})
        self.assertEqual(r.status, 200, r.body)
        return json.loads(r.body)["thread"]

    def post(self, markdown: str, version: str | None = None, **more):
        text, marks = drawn(markdown)
        return self.api("/app/v1/artifacts/wisp/places", "POST",
                        {"slug": "board", "version": version or self.version(), "text": text, "marks": marks, **more})

    def tell(self, markdown: str) -> dict:
        r = self.post(markdown)
        self.assertEqual(r.status, 200, r.body)
        return json.loads(r.body)["places"]

    def threads(self) -> dict:
        r = self.api("/app/v1/artifacts/wisp/page?slug=board")
        return {t["id"]: t for t in json.loads(r.body)["threads"]}

    def test_a_reworded_passage_is_about_where_it_was(self):
        """Never said to be what it became: another month of the page looks the same as an edit."""
        was = "# Costs\n\nRent is 900 euros a month.\n\nPower is 80 euros a month."
        tid = self.comment(picked(was, "900"))
        self.assertEqual(self.tell(was)[tid]["how"], "same")
        self.edit(2)
        place = self.tell(was.replace("900", "950"))[tid]
        self.assertEqual((place["how"], place["exact"]), ("near", "950"))
        self.assertEqual(self.threads()[tid]["place"], place)       # and for a device that has not told its text yet
        self.edit(3)
        self.assertNotIn("place", self.threads()[tid])              # read by none: nothing is said of it
        place = self.tell("Summary of the year.\n\n" + was.replace("900", "950"))[tid]
        self.assertEqual((place["how"], place["exact"]), ("near", "950"))
        self.edit(4)
        self.assertEqual(self.tell(was)[tid]["how"], "same")

    def test_the_words_moved_with_their_line_are_the_same(self):
        was = "# Costs\n\nRent is 900 euros a month.\n\nPower is 80 euros."
        tid = self.comment(picked(was, "900 euros"))
        self.tell(was)
        self.edit(2)
        place = self.tell("# Costs\n\nPower is 80 euros.\n\nRent is 900 euros a month.")[tid]
        self.assertEqual((place["how"], place["exact"]), ("same", "900 euros"))

    def test_one_of_many_equal_cells_is_the_one_selected(self):
        rows = "\n".join(f"| item{i} | ok | ok |" for i in range(12))
        was = "| Name | First | Second |\n|---|---|---|\n" + rows
        for nth in range(24):
            anchor = picked(was, "ok", nth)
            tid = self.comment(anchor)
            self.assertEqual(self.tell(was)[tid]["start"], anchor["start"], nth)

    def test_a_filter_or_a_tab_loses_nothing(self):
        """The page shows less of itself for a while: the comment is not on it now, and is again when the text is back."""
        was = "# Costs\n\nRent is 900 euros.\n\nPower is 80 euros."
        tid = self.comment(picked(was, "900"))
        self.tell(was)
        self.assertIsNone(self.tell("# Income\n\nSalary is 3000 euros.")[tid])
        self.assertIsNone(self.tell("# Costs\n\nPower is 80 euros.")[tid])      # nor said to be removed: only filtered
        self.assertEqual(self.tell(was)[tid]["how"], "same")
        self.edit(2)
        gone = self.tell("# Costs\n\nPower is 80 euros.")[tid]                  # another version: about where it was
        self.assertEqual(gone["how"], "near")
        self.assertEqual(self.tell(was.replace("80", "85"))[tid]["how"], "same")
        self.assertIsNone(self.tell("# Costs\n\nPower is 80 euros.")[tid])      # it is on this version, only not on show

    def test_no_other_row_or_month_ever_takes_its_place(self):
        """A filter over two versions once gave the comment on one row to another, for good; and another month was said to
        be what the passage became, with nothing edited."""
        def table(*rows):
            return "# Clients\n\n| Name | For | State |\n|---|---|---|\n" + "\n".join(f"| {' | '.join(r)} |" for r in rows)
        rows = [("Ada", "gas", "open"), ("Bob", "gas", "closed"), ("Cy", "light", "held")]
        tid = self.comment(picked(table(*rows), "open"))
        self.assertEqual(self.tell(table(*rows))[tid]["how"], "same")
        self.edit(2)
        self.assertEqual(self.tell(table(rows[0]))[tid]["how"], "same")
        self.edit(3)
        self.assertEqual(self.tell(table(rows[1]))[tid]["how"], "near")
        self.assertEqual((self.tell(table(*rows))[tid]["how"], self.threads()[tid]["place"]["exact"]), ("same", "open"))
        jan, feb = (f"# Costs\n\nJanuary February\n\n| Item | Cost |\n|---|---|\n| Rent | {a} |\n| Light | {b} |"
                    for a, b in ((900, 80), (910, 95)))
        tid = self.comment(picked(jan, "80"))
        self.assertEqual(self.tell(jan)[tid]["how"], "same")
        self.assertIsNone(self.tell(feb)[tid])
        self.edit(4)
        self.assertEqual(self.tell(feb)[tid]["how"], "near")
        self.assertEqual(self.tell(jan)[tid]["how"], "same")

    def test_a_half_drawn_text_costs_nothing(self):
        was = "Rent is 900 euros."
        tid = self.comment(picked(was, "900"))
        self.tell("Rent is loading euros.")
        self.assertEqual(self.tell(was)[tid]["how"], "same")
        self.edit(2)
        self.assertEqual(self.tell("Rent is loading euros.")[tid]["how"], "near")
        self.assertEqual(self.tell(was + "\n\nPower is 80.")[tid]["how"], "same")
        for less in ("Rent is loading euros.", "Nothing here", ""):              # nor for the other devices
            self.tell(less)
            self.assertEqual(self.threads()[tid]["place"]["how"], "same", less)

    def test_nothing_is_kept_of_a_text_whose_page_changed_meanwhile(self):
        was = "Rent is 900 euros."
        tid = self.comment(picked(was, "900"))
        text, marks = drawn(was)
        page_places.follow("wisp", BOARD, self.version(), text, marks, lambda: False)
        self.assertNotIn("place", self.threads()[tid])

    def test_how_often_it_was_there_is_a_positive_number_and_only_for_a_page(self):
        anchor = picked("Rent is 900 euros.", "900")
        for wrong in (0, -1, True, "1", 1.5):
            with self.assertRaises(doc_comments.Refused):
                doc_comments._anchor({**anchor, "times": wrong}, BOARD)
        self.assertEqual(doc_comments._anchor(anchor, BOARD)["times"], 1)
        self.assertNotIn("times", doc_comments._anchor(anchor, "notes/docs/a.md"))

    def test_a_comment_made_before_is_found_only_where_its_text_proves_it(self):
        was = "Rent is 900 euros a month.\n\nPower is 900 euros a year."
        old = before(picked(was, "900"))
        lone = {"exact": "nine hundred", "prefix": "The rent was ", "suffix": " euros.", "start": 0}
        found, lost = self.comment(old, "older"), self.comment(lone, "older")
        places = self.tell(was)
        self.assertEqual((places[found]["how"], places[found]["exact"]), ("same", "900"))
        self.assertIsNone(places[lost])
        self.assertIsNone(self.threads()[lost]["place"])
        self.edit(2)
        self.assertIsNone(self.tell(was.replace("900 euros a month", "950 euros a month"))[found])

    def test_an_old_comment_on_one_of_several_equal_texts_is_not_guessed(self):
        was = "\n\n".join(["ok"] * 5)
        tid = self.comment({"exact": "ok", "prefix": "", "suffix": "", "start": 0}, "older")
        self.assertIsNone(self.tell(was)[tid])

    def test_words_shown_in_capitals_and_characters_of_two_units(self):
        was = "😀 Total 😀 cost\n\nTotal cost"
        anchor = {**picked(was, "Total cost"), "exact": "TOTAL COST"}
        tid = self.comment(anchor)
        place = self.tell(was)[tid]
        self.assertEqual((place["exact"], place["start"]), ("Total cost", anchor["start"]))

    def test_telling_the_text_changes_no_revision(self):
        """Two devices that show the page differently would each make the other read it again, for ever."""
        was = "Rent is 900 euros."
        self.comment(picked(was, "900"))
        before = doc_comments.revisions("wisp")[BOARD]
        self.tell(was)
        self.edit(2)
        self.tell("Rent is 950 euros.")
        self.assertEqual(doc_comments.revisions("wisp")[BOARD], before)

    def test_the_text_of_another_version_is_refused_and_so_is_a_wrong_one(self):
        self.comment(picked("Rent is 900 euros.", "900"))
        self.assertEqual(self.post("Rent", "0" * 16).status, 409)
        self.assertEqual(self.post("Rent", marks=[[0, "script"]]).status, 400)
        self.assertEqual(self.post("Rent", marks=[[5, "p"], [1, "p"]]).status, 400)
        self.assertEqual(self.post("Rent", text=None).status, 400)
        self.assertEqual(self.post("Rent", slug="nope").status, 404)
        self.assertEqual(self.post("Rent", slug="../board").status, 400)

    def test_the_instance_is_told_what_the_page_showed(self):
        was = "Rent is 900 euros a month."
        tid = self.comment(picked(was, "900"))
        self.tell(was)
        self.edit(2)
        self.tell(was.replace("900", "950"))
        told = 'The place is only approximate, near "950"'
        self.assertIn(told, doc_comments.block("wisp", tid, f"p-{1:016x}"))
        copy = (self.inst / "wisp" / "notes" / "artifact-comments" / "board.md").read_text()
        self.assertIn(told, copy)
        self.edit(3)                                                           # not shown yet: nothing is claimed of it
        self.assertNotIn("approximate", doc_comments.block("wisp", tid, f"p-{1:016x}"))

    def test_only_the_texts_in_use_are_kept(self):
        import os
        was = "Rent is 900 euros a month."
        self.comment(picked(was, "900"))
        self.tell(was)
        folder = page_places._folder("wisp")
        [first] = folder.iterdir()
        (folder / f"{'0' * 32}.json").write_text("{}")
        for path in folder.iterdir():
            os.utime(path, (1, 1))
        self.edit(2)
        self.tell(was + "\n\nPower is 80.")
        self.assertEqual(list(folder.iterdir()), [first])                      # the one it was selected in stays
        first.write_text("{")                                                  # damaged: found again by its words
        self.assertEqual(self.tell(was + "\n\nPower is 80.")["c1"]["how"], "same")

    def test_the_twin_of_a_passage_not_on_show_is_not_taken_for_it(self):
        """Two rows equal for longer than what is kept around a selection, and the first text told has only the other: it
        was once said to be the passage, for certain, and stayed so when both were on show."""
        row = "The quarterly rent review covers the standard amount of 900 euros in total for this unit today."
        was = f"Unit A. {row}\n\nUnit B. {row}"
        anchor = picked(was, "900", 1)
        tid = self.comment(anchor)
        self.assertEqual(self.tell(f"Unit A. {row}")[tid]["how"], "near")
        place = self.tell(was)[tid]
        self.assertEqual((place["how"], place["start"]), ("same", anchor["start"]))

    def test_a_kept_text_that_cannot_be_read_for_a_moment_is_not_given_up(self):
        was = "Rent is 900 euros a month."
        tid = self.comment(picked(was, "900"))
        self.tell(was)
        self.edit(2)
        [kept] = page_places._folder("wisp").iterdir()
        good = kept.read_text()
        kept.write_text("{")
        self.tell("Rent is 950 euros a month.")
        kept.write_text(good)
        self.assertEqual(self.tell("Rent is 950 euros a month.")[tid]["how"], "near")

    def test_a_deck_and_a_comment_on_the_whole_page_have_no_place(self):
        self.pids += 1
        self.api("/app/v1/docs/wisp/comment", "POST", {"pid": f"p-{1:016x}", "doc": BOARD, "sha": self.version(),
                                                       "text": "Nice", "send": "", "anchor": None})
        self.assertEqual(self.tell("Rent"), {})
        self.assertNotIn("place", self.threads()["c1"])

    def test_never_certain_of_the_wrong_passage(self):
        """Random pages of rows that share their words, edited at random: what is said to be certain is the row it was."""
        rng = random.Random(7)
        words = ["rent", "power", "water", "gas", "phone", "total", "ok", "done"]
        sure = 0
        for _ in range(1500):
            lines = [[f"k{i}", *rng.choices(words, k=3)] for i in range(rng.randint(2, 7))]
            old = "\n\n".join(" ".join(x) for x in lines)
            i, j = rng.randrange(len(lines)), rng.randint(1, 3)
            word = lines[i][j]
            nth = sum(x.count(word) for x in lines[:i]) + lines[i][:j].count(word)
            now = [list(x) for x in lines]
            for _ in range(rng.randint(1, 3)):
                what, k = rng.random(), rng.randrange(len(now)) if now else 0
                if what < .3 and len(now) > 1:
                    now.pop(k)
                elif what < .5:
                    now.insert(k, [f"n{rng.randrange(99)}", *rng.choices(words, k=3)])
                elif what < .7:
                    rng.shuffle(now)
                elif now:
                    now[k][rng.randint(1, 3)] = rng.choice(words)
            new = "\n\n".join(" ".join(x) for x in now)
            anchor = picked(old, word, nth)
            if anchor["exact"] != word:
                continue
            a, b = (comment_place.shown_page(*web_md.anchor_text(x)) for x in (old, new))
            thread = {"doc": BOARD, "sha": "1", "anchor": anchor}
            place, base = page_places._followed(thread, "1", "t", a, lambda _: None, comment_place.compare)
            if place["how"] != "same":
                continue
            self.assertEqual(place["start"], anchor["start"])
            place, _ = page_places._followed({**thread, "base": base}, "2", "u", b, lambda _: a, comment_place.compare)
            if place["how"] in ("same", "rewritten"):
                sure += 1
                line = b.text[b.text.rfind("\n", 0, place["start"]) + 1:].split("\n")[0].split()
                self.assertEqual(line[0], f"k{i}", (old, new, place))
        self.assertGreater(sure, 300)


class PageScriptTest(unittest.TestCase):
    def test_every_page_but_a_deck_has_the_script_before_the_selections(self):
        self.assertIn("defineProperty(window, 'shaftPlaces'", artifacts.PLACES_JS)
        self.assertNotIn("</script", artifacts.PLACES_JS)
        for never in ("fetch(", "XMLHttpRequest", "postMessage", "localStorage", "innerHTML"):
            self.assertNotIn(never, artifacts.PLACES_JS)

    @requires_node
    def test_the_script_reads_a_page_as_the_server_expects(self):
        """Its walk on a small tree: lines, cells and white space, with nothing of scripts and styles. A span the style
        draws as its own line ends a word: two such labels once read as one word, and their comment was never found."""
        js = """
        const text = data => ({nodeType: 3, data, length: data.length});
        const el = (tagName, ...childNodes) => ({nodeType: 1, tagName, childNodes});
        const drawn = (display, node) => ({...node, display});
        globalThis.window = globalThis;
        globalThis.getComputedStyle = node => ({display: node.display || 'inline'});
        globalThis.document = {body: el('BODY', el('SCRIPT', text('var x')), text('\\n  '), el('H2', text('Costs')),
          el('UL', el('LI', text(' Rent \\n is '), el('B', text(' 900')))),
          el('TABLE', el('TR', el('TH', text('A')), el('TH', text('B'))), el('TR', el('TD', text('1')), el('TD', text('2')))),
          el('PRE', text('a  b\\n c')),
          el('P', drawn('block', el('SPAN', text('Paid'))), drawn('block', el('SPAN', text('monthly'))),
             el('B', text('in')), el('I', text('line'))))};
        """ + artifacts.PLACES_JS + "\nshaftPlaces = {read: () => 0};      // a page's own script cannot replace it\nconsole.log(JSON.stringify(shaftPlaces.read()));"
        out = subprocess.run([NODE, "-e", js], capture_output=True, text=True, timeout=NODE_TIMEOUT_S)
        self.assertEqual(out.returncode, 0, out.stderr)
        told = json.loads(out.stdout)
        page_places._checked(told["text"], told["marks"])
        self.assertEqual([x for x in told["text"].split("\n") if x.strip()], ["Costs", "Rent is 900", "A\tB", "1\t2", "a  b", " c",
                                                                          "Paid", "monthly", "inline"])
        page = comment_place.shown_page(told["text"], [tuple(m) for m in told["marks"]])
        self.assertEqual([o[0] for o in page.over][:4], ["h2", "li1", "table", "tr"])


if __name__ == "__main__":
    unittest.main()
