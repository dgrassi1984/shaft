"""Keep the recording label from driving the menu bar status item into a render loop."""
from __future__ import annotations

import re
import unittest
from pathlib import Path

MACOS = Path(__file__).resolve().parents[2] / "apps" / "shaft" / "macOS"


class MeetingMenuLabelTest(unittest.TestCase):
    def test_menu_bar_label_avoids_timeline_view_render_loop(self):
        menu = (MACOS / "Meetings" / "MeetingMenu.swift").read_text()
        label = re.search(r"(?ms)^struct MeetingMenuLabel\s*:\s*View\s*\{(.*?)^\}", menu)
        self.assertIsNotNone(label, "MeetingMenuLabel struct is missing")
        body = re.sub(r"//[^\n]*", "", label.group(1))
        self.assertNotRegex(body, r"\bTimelineView\b")

        app = (MACOS / "SHAFTApp.swift").read_text()
        self.assertRegex(app, r"\bMenuBarExtra\s*\{[^{}]*\}\s*label:\s*\{\s*MeetingMenuLabel\s*\(")
