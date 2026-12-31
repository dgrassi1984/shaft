"""A quit from the Dock or an update closed a sheet before the app was asked, with the text typed in it (2026-12-31).
A sheet that is written in says `staysThroughQuit()`; a new one that does not fails here."""
import re
import unittest
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "apps" / "shaft"
FIELD = re.compile(r"\b(?:TextField|SecureField|TextEditor)\(")
# What a view shown in a sheet usually has.
SHEET = re.compile(r"\.sheetFrame\(|\\\.dismiss\)|interactiveDismissDisabled\(|let cancel: \(\) -> Void")
# Sheets whose fields are in a view of theirs, or that have none of the marks above.
WRITTEN_IN = {"RatingSheet", "DecisionSheet", "GroupContextSheet", "NewReminderForm", "ContactSheet", "ContactTopicEditor",
              "WordsAndPeopleSheet", "NewDocumentSheet", "ShareFolderSheet", "InstanceLoginSheet", "InstanceKeySheet",
              "AddSSHHostSheet", "AddGoogleAccountSheet", "TelegramSetupSheet", "SupervisorSettingsPane", "CommentComposer",
              "DocumentEditor"}
EXEMPT = {
    "ContactDocumentPicker": "a search",
    "GroupSourcePicker": "a search",
    "DeleteInstanceSheet": "the name typed again to confirm",
    "ModelPickerView": "a search, in a popover",
    "SpeakerNamingPopover": "a popover, not a sheet",
    "VoiceSettingsSection": "a section of the settings, not a sheet",
}


def structs() -> dict[str, str]:
    found = {}
    for area in ("Shared", "macOS"):
        for path in sorted((APP / area).rglob("*.swift")):
            source = re.sub(r"(?m)^\s*//.*", "", path.read_text())
            for at in re.finditer(r"(?m)^(?:\w+ )*struct (\w+)[^{]*\{", source):      # it ends at the margin, as it began
                found[at[1]] = re.split(r"(?m)^\}", source[at.end():], maxsplit=1)[0]
    return found


class SheetsQuitTest(unittest.TestCase):
    def test_a_sheet_that_is_written_in_stays_through_a_quit(self):
        views = structs()
        self.assertEqual((WRITTEN_IN | set(EXEMPT)) - set(views), set(), "a view named here is gone")
        looks = {name for name, code in views.items() if FIELD.search(code) and SHEET.search(code)}
        missing = [name for name in sorted((looks | WRITTEN_IN) - set(EXEMPT)) if ".staysThroughQuit()" not in views[name]]
        self.assertEqual(missing, [], "no staysThroughQuit()")

    def test_instance_settings_in_a_sheet_stay_through_a_quit(self):
        found = 0
        for area in ("Shared", "macOS"):
            for path in sorted((APP / area).rglob("*.swift")):
                for at in re.finditer(r"(?ms)^( *)\.sheet\(.*?^\1\}(?!\) \{)", path.read_text()):
                    if "InstanceSettingsView(" in at[0]:
                        found += 1
                        self.assertIn(".staysThroughQuit()", at[0], path.name)
        self.assertEqual(found, 4)

    def test_a_comment_written_over_the_comments_keeps_the_sheet_under_it(self):
        self.assertIn(".presentationPreventsAppTermination(composing == nil ? nil : true)",
                      structs()["CommentThreadsSheet"])


if __name__ == "__main__":
    unittest.main()
