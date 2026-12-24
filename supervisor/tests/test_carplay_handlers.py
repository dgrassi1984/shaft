"""CarPlay handlers run off the main queue: every one must be @Sendable and hop to the main actor (CarMain.run).

Bug (0.103.0, in the car): End on the voice screen crashed the app. CPVoiceControlTemplate delivers its buttons on an
XPC queue; the closure, written inside a @MainActor class, was isolated to the main actor, and Swift trapped
(_dispatch_assert_queue_fail in `closure #2 in CarVoiceController.buttons(_:)`). No test can tap a car screen, so this
checks the source for `@Sendable` and an initial `CarMain.run` hop after any literal logging calls.
Empty template completions may omit the hop.
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

CARPLAY = Path(__file__).resolve().parents[2] / "apps" / "shaft" / "iOS" / "CarPlay"
CALLBACK = re.compile(r"\b(CP\w*(?:Button|Action)\(|\.handler\s*=|(?:present|dismiss|push|pop|setRoot)Template\()")
STRING = r'"(?:[^"\\\n]|\\[^\n])*"'
NUMBER = r'[+-]?\d+(?:\.\d+)?'
TOKEN = re.compile(rf"(?P<callback>{CALLBACK.pattern})|{STRING}|{NUMBER}|//[^\n]*|/\*|\w+|\S")
BLOCK_COMMENT = re.compile(r"/\*|\*/")
SIGNATURE = re.compile(r"@ Sendable (?:\[ [^\[\]{}]*\] )?(?:\w+(?: , \w+)* in )?")
# Recognize scalar logging arguments and exclude string interpolation.
LITERAL = rf'(?:\w+ : )?(?:\. \w+|{NUMBER}|true|false|nil|"(?:[^"\\\n]|\\[^\n(])*")'
LOG_CALL = re.compile(rf"UXLog \. shared \. record \( {LITERAL}(?: , {LITERAL})* \) ")
HOP = re.compile(r"CarMain \. run (?:\{|\()")


def swift_tokens(source):
    offset = 0
    while match := TOKEN.search(source, offset):
        offset = match.end()
        if match[0] == "/*":
            depth = 1
            for delimiter in BLOCK_COMMENT.finditer(source, offset):
                depth += 1 if delimiter[0] == "/*" else -1
                if depth == 0:
                    offset = delimiter.end()
                    break
            else:
                raise AssertionError("unclosed Swift block comment")
        elif not match[0].startswith("//"):
            yield match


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
                              f"{path.name}:{number}: a CarPlay callback must open with `{{ @Sendable`")
        self.assertGreaterEqual(seen, 8, "the CarPlay callback pattern matched too few closures")

    def test_handlers_reach_the_main_actor(self):
        seen = 0
        end_seen = False
        for path in sorted(CARPLAY.glob("*.swift")):
            source = path.read_text()
            if path.name == "CarVoiceController.swift":
                self.assertIn("enum CarMain", source, "CarMain, the hop to the main actor, is missing")
            count, has_end = self.assert_callbacks_hop(path.name, source)
            seen += count
            end_seen |= path.name == "CarVoiceController.swift" and has_end
        self.assertTrue(end_seen, 'CPBarButton(title: "End") must have a trailing closure')
        self.assertGreaterEqual(seen, 8, "the CarPlay callback pattern matched too few closures")

    def assert_callbacks_hop(self, filename, source):
        matches = list(swift_tokens(source))
        tokens = [match[0] for match in matches]
        seen = 0
        end_seen = False
        for index, match in enumerate(matches):
            if match.lastgroup != "callback":
                continue
            start = index + 1
            if match[0].endswith("("):
                depth = 1
                while start < len(tokens) and depth:
                    token = tokens[start]
                    depth += int(token.endswith("(")) - int(token == ")")
                    start += 1
            if tokens[start:start + 1] != ["{"]:
                continue
            seen += 1
            end_seen |= tokens[index:start] == ["CPBarButton(", "title", ":", '"End"', ")"]
            line = source.count("\n", 0, match.start()) + 1
            location = f"{filename}:{line}"
            body = " ".join(tokens[start + 1:])
            signature = SIGNATURE.match(body)
            self.assertTrue(signature, f"{location}: a CarPlay callback must open with @Sendable")
            body = body[signature.end():]
            if match[0].endswith("Template(") and body.startswith("}"):
                continue
            while log := LOG_CALL.match(body):
                body = body[log.end():]
            if not HOP.match(body):
                self.fail(f"{location}: the first statement must hop through CarMain.run")

        return seen, end_seen

    def test_handler_hop_guard_rejects_missing_or_delayed_hops(self):
        end_hop = "CarMain.run { self?.end() }"
        row_hop = "CarMain.run { self?.talk() }"
        source = f'''
CPBarButton(title: "End") {{ @Sendable [weak self] _ in
    /* A comment with a /* nested */ comment. */
    UXLog.shared.record(
        .control, "end (//)", // The string contains punctuation.
        surface: .carplay)
    {end_hop}
}}
item.handler = {{ @Sendable [weak self] _, done in
    {row_hop}
    done()
}}
'''
        self.assertEqual(self.assert_callbacks_hop("example.swift", source), (2, True))
        for old, new in ((end_hop, "self?.end()"), (row_hop, "self?.talk()"),
                         (end_hop, "self?.end()\n    " + end_hop), (end_hop, ""),
                         ('"end (//)"', "self?.eventName()"), ('"end (//)"', r'"\(self?.eventName())"')):
            with self.subTest(replacement=new), self.assertRaisesRegex(AssertionError, "first statement must hop"):
                self.assert_callbacks_hop("example.swift", source.replace(old, new))


if __name__ == "__main__":
    unittest.main()
