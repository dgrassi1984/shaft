"""The template's write guard: an instance never rewrites a document over an edit it has not read (2026-12-11)."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "template"))
from shaft import tools
if not hasattr(tools, "DOCS_DIR"):
    raise unittest.SkipTest("template/ predates the document write guard: merge it into template first")

from supervisor import doc_comments


class DocGuardTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="shaft-doc-guard-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        (self.root / "notes/docs").mkdir(parents=True)
        self.doc = self.root / "notes/docs/plan.md"
        self.doc.write_text("one\ntwo\n")
        with mock.patch.object(tools.Toolbox, "_discover_broker", return_value={}):
            self.box = tools.Toolbox(self.root)

    def write(self, text, path="notes/docs/plan.md", **args):
        return self.box._t_write_file(path, text, **args)

    def test_an_edit_made_after_the_read_is_never_overwritten(self):
        self.box._t_read_file("notes/docs/plan.md")
        self.doc.write_text("one\ntwo\nthe operator's line\n")
        out = self.write("one\nmine\n", replace=True)
        self.assertIn("changed since you last read it", out)
        self.assertIn("the operator's line", self.doc.read_text())
        self.box._t_read_file("notes/docs/plan.md")
        self.assertIn("wrote", self.write("one\nmine\nthe operator's line\n", replace=True))
        self.assertIn("wrote", self.write("again\n", replace=True))            # its own write counts as seen

    def test_a_document_not_read_in_this_run_is_not_rewritten(self):
        self.assertIn("not read it in this run", self.write("mine\n", replace=True))
        self.assertIn("wrote", self.write("one\ntwo\nthree\n"))                 # dropping nothing is always fine
        self.assertEqual(self.doc.read_text(), "one\ntwo\nthree\n")

    def test_an_append_does_not_count_as_a_read(self):
        self.box._t_append_file("notes/docs/plan.md", "three")
        self.assertIn("not read it", self.write("mine\n", replace=True))
        self.box._t_read_file("notes/docs/plan.md")
        self.box._t_append_file("notes/docs/plan.md", "four")
        self.assertIn("wrote", self.write("mine\n", replace=True))

    def test_other_notes_are_as_before(self):
        (self.root / "notes/log.md").write_text("a\n")
        self.assertIn("would drop", self.write("b\n", "notes/log.md"))
        self.assertIn("wrote", self.write("b\n", "notes/log.md", replace=True))

    def test_the_skills_example_is_a_suggestion_the_supervisor_reads(self):
        text = (tools.Path(tools.__file__).parents[1] / "skills/working-on-a-document.md").read_text()
        example = text.split("````\n")[1]
        _, [one], wrong = doc_comments.take_suggestions(example)
        self.assertEqual(wrong, [])
        self.assertIn("in March", one["old"])
        self.assertIn("in April", one["new"])


if __name__ == "__main__":
    unittest.main()
