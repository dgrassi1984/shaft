"""CarPlay handlers run off the main queue: every one must be @Sendable and hop to the main actor (CarMain.run).

Bug (0.103.0, in the car): End on the voice screen crashed the app. CPVoiceControlTemplate delivers its buttons on an
XPC queue; the closure, written inside a @MainActor class, was isolated to the main actor, and Swift trapped
(_dispatch_assert_queue_fail in `closure #2 in CarVoiceController.buttons(_:)`). No test can tap a car screen, so this
checks the source: a CarPlay handler or completion that opens without `@Sendable` inherits the main actor again.
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

CARPLAY = Path(__file__).resolve().parents[2] / "apps" / "shaft" / "iOS" / "CarPlay"
CALLBACK = re.compile(r"\b(CP\w*(?:Button|Action)\(|\.handler\s*=|(?:present|dismiss|push|pop|setRoot)Template\()")


class CarPlayHandlersTest(unittest.TestCase):
    def test_every_carplay_callback_is_sendable(self):
        files = sorted(CARPLAY.glob("*.swift"))
        self.assertTrue(files, "no CarPlay sources found")
        seen = 0
        for path in files:
            for number, line in enumerate(path.read_text().splitlines(), 1):
                code = line.split("//", 1)[0]
                match = CALLBACK.search(code)
                if not match or "{" not in code[match.end():]:
                    continue
                seen += 1
                self.assertIn("{ @Sendable", code[match.end():],
                              f"{path.name}:{number}: a CarPlay callback must be `{{ @Sendable …` and use CarMain.run")
        self.assertGreaterEqual(seen, 8, "the CarPlay callbacks were not found: the pattern no longer matches the code")

    def test_handlers_reach_the_main_actor(self):
        controller = (CARPLAY / "CarVoiceController.swift").read_text()
        self.assertTrue("enum CarMain" in controller, "CarMain, the hop to the main actor, is missing")
        # End is a bar button since Mute came back beside Add and Send (the car takes two action buttons).
        end = re.search(r'CPBarButton\(title: "End"\) \{ @Sendable \[weak self\] _ in CarMain\.run', controller)
        self.assertTrue(end, "End must hop to the main actor through CarMain.run")


if __name__ == "__main__":
    unittest.main()
