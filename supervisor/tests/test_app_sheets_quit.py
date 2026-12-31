"""A quit from the Dock or an update closed a sheet before the app was asked, with the text typed in it (2026-12-31).
A sheet that is written in says `staysThroughQuit()`, and so does one under it. Every `.sheet(` of the Mac app is looked
at, with the views it shows and the views in those, so a new sheet that does not say it fails here."""
import re
import unittest
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "apps" / "shaft"
FIELD = re.compile(r"\b(?:TextField|SecureField|TextEditor)\(")
STAYS = re.compile(r"\.staysThroughQuit\(\)|\.presentationPreventsAppTermination\(")
# Nothing to lose in these.
EXEMPT = {
    "ContactDocumentPicker": "a search",
    "GroupSourcePicker": "a search",
    "ModelPickerView": "a search",
    "DeleteInstanceSheet": "the name typed again to confirm",
    "GoogleSetupSheet": "the address is kept as it is typed",
    "SidePanel": "a sheet on the iPhone only",
}
# Opened through a function, or beside another view in one sheet: looked at by name.
NAMED = ("InstanceLoginSheet", "AddSSHHostSheet", "SupervisorSettingsPane")


def block(source: str, start: int) -> str:
    """From the first brace at or after `start` to the one that closes it."""
    at = source.index("{", start)
    depth = 0
    for end in range(at, len(source)):
        depth += {"{": 1, "}": -1}.get(source[end], 0)
        if depth == 0:
            return source[at:end + 1]
    raise AssertionError("a brace that is never closed")


def mac_only(source: str) -> str:
    """Without comments, strings' text and what only iOS compiles."""
    source = re.sub(r'(?m)//.*$', "", re.sub(r'"(?:\\.|[^"\\\n])*"', '""', source))
    kept, stack = [], []
    for line in source.splitlines():
        word = line.strip()
        if word.startswith("#if"):
            stack.append(False if word.startswith("#if os(iOS)") else True if word.startswith("#if os(macOS)") else None)
        elif word.startswith("#else") and stack:
            stack[-1] = None if stack[-1] is None else not stack[-1]
        elif word.startswith("#endif") and stack:
            stack.pop()
        elif False not in stack:
            kept.append(line)
    return "\n".join(kept)


def sources() -> dict[Path, str]:
    return {path: mac_only(path.read_text()) for area in ("Shared", "macOS") for path in sorted((APP / area).rglob("*.swift"))}


def sheets(text: str) -> list[tuple[int, int, str]]:
    """Where each `.sheet(…) { … }` begins and ends, and what it shows."""
    found = []
    for at in re.finditer(r"\bsheet\((?:item|isPresented):", text):
        depth, end = 1, text.index("(", at.start()) + 1
        while depth:
            depth += {"(": 1, ")": -1}.get(text[end], 0)
            end += 1
        body = block(text, end)
        found.append((at.start(), text.index("{", end) + len(body), body))
    return found


def inline(code: str) -> str:
    """Without the sheets it opens itself."""
    for start, end, _ in reversed(sheets(code)):
        code = code[:start] + code[end:]
    return code


class SheetsQuitTest(unittest.TestCase):
    def test_every_sheet_that_is_written_in_stays_through_a_quit(self):
        files = sources()
        views = {at[1]: block(text, at.start()) for text in files.values()
                 for at in re.finditer(r"\bstruct (\w+)[^{]*?: [^{]*?\bView\b", text)}
        self.assertEqual(set(EXEMPT) - set(views), set(), "a view named here is gone")

        def shown(code: str) -> set[str]:
            return {name for name in re.findall(r"\b([A-Z]\w+)\s*[({]", code) if name in views}

        def written(code: str, seen: frozenset = frozenset()) -> bool:
            """In it, or in a sheet over it, which goes with it."""
            return bool(FIELD.search(code)) or any(written(views[name], seen | {name})
                                                   for name in shown(code) - seen - set(EXEMPT))

        def stays(code: str, seen: frozenset = frozenset()) -> bool:
            """It says so, or a view in the same sheet does."""
            code = inline(code)
            return bool(STAYS.search(code)) or any(stays(views[name], seen | {name}) for name in shown(code) - seen)

        looked = [(path, *sheet) for path, text in files.items() for sheet in sheets(text)]
        self.assertGreater(len(looked), 40)
        self.assertEqual([f"{path.name}: {' '.join(body.split())[:90]}" for path, _, _, body in looked
                          if written(body) and not stays(body)], [])
        self.assertEqual([name for name in NAMED if not STAYS.search(views[name])], [])


if __name__ == "__main__":
    unittest.main()
