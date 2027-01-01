import Foundation
import Testing

struct MacLayoutPinTests {
    private func source(_ path: String) throws -> String {
        let repo = URL(filePath: #filePath)
            .deletingLastPathComponent()  // SHAFTKitTests
            .deletingLastPathComponent()  // Tests
            .deletingLastPathComponent()  // SHAFTKit
            .deletingLastPathComponent()  // Packages
            .deletingLastPathComponent()  // shaft
            .deletingLastPathComponent()  // apps
            .deletingLastPathComponent()  // repository
        return try String(contentsOf: repo.appending(path: "apps/shaft/" + path), encoding: .utf8)
    }

    @Test func theMacChatColumnKeepsAWidthOfItsOwn() throws {
        let source = try source("macOS/MacRoot.swift")
        // AppKit crash: "more Update Constraints in Window passes than there are views in the window", 2026-11-04.
        #expect(source.contains("navigationSplitViewColumnWidth(min: MacRoot.splitChatMinimum, ideal:"))
        #expect(source.contains("static let splitChatMinimum: CGFloat = ChatShell.chatMinimum - ChatShell.inspectorWidth"))
    }

    /// Bug (2026-12-04): Meetings in a main window 780 pt wide, its sidebar open, ended the app ("more Update Constraints
    /// in Window passes than there are views in the window"). The detail runs under the floating sidebar, so its least
    /// as measured (Meetings' 300 pt list and more) counted the sidebar once and the split view added it again: the
    /// sidebar hid, came back, hid. Reproduced 3 of 3 launches with "NSWindow Frame main" at 780 × 532 and the sidebar
    /// saved open, then `place meetings`; 0 of 3 with the column's least its own.
    @Test func theDetailColumnsLeastIsNeverWhatItShows() throws {
        let source = try source("macOS/MacRoot.swift")
        let zeroed = try #require(source.range(of: ".frame(minWidth: 0, maxWidth: .infinity, maxHeight: .infinity)"))
        let column = try #require(source.range(of: "navigationSplitViewColumnWidth(min: MacRoot.splitChatMinimum"))
        let stack = try #require(source.range(of: "NavigationStack(path: $state.path) {"))
        // The frame wraps the stack and its inset, inside the column's own width.
        let stackEnd = try #require(source.range(of: "\n            }\n", range: stack.upperBound..<zeroed.lowerBound))
        let contentEnd = try #require(source.range(of: "\n            }\n", options: .backwards,
                                                   range: stack.upperBound..<zeroed.lowerBound))
        let between = source[contentEnd.upperBound..<zeroed.lowerBound].split(separator: "\n")
        #expect(between.map { $0.trimmingCharacters(in: .whitespaces) }.allSatisfy { $0.isEmpty || $0.hasPrefix("//") })
        #expect(!source[stack.upperBound..<stackEnd.lowerBound].contains(".frame(minWidth: 0"))
        #expect(zeroed.upperBound < column.lowerBound)
    }

    /// Bug (2026-12-04): the recording pill widened at 1:00:00 and changed the detail column's least until AppKit crashed.
    @Test func theRecordingPillNeverReachesTheColumnsLeast() throws {
        let source = try source("macOS/MacRoot.swift")
        let stack = try #require(source.range(of: "NavigationStack(path: $state.path) {"))
        let column = try #require(source.range(of: "navigationSplitViewColumnWidth(min: MacRoot.splitChatMinimum",
                                                range: stack.upperBound..<source.endIndex))
        let detail = source[stack.upperBound..<column.lowerBound]
        let inset = try #require(detail.range(of: "\n            .safeAreaInset(edge: .top"))
        let insetEnd = try #require(detail.range(of: "\n            }\n", range: inset.upperBound..<detail.endIndex))
        let zeroed = try #require(detail.range(of: ".frame(minWidth: 0, maxWidth: .infinity, maxHeight: .infinity)"))
        #expect(detail[inset.upperBound..<insetEnd.lowerBound].contains("RecordingPill("))
        #expect(insetEnd.upperBound < zeroed.lowerBound)
    }

    /// Bug (2026-12-04): SwiftUI's timer text widened when the recording reached an hour.
    @Test func recordingTimersKeepTheirWidthAtTheHour() throws {
        let pill = "Shared/Meetings/RecordingPill.swift"
        let timer = #"\bText\s*\([^,]+,\s*style:\s*\.timer\b"#
        for path in [pill, "Shared/Root/MeetingsRow.swift", "macOS/Meetings/MeetingsWindow.swift"] {
            var view = try source(path)
            if path == pill {
                view = view.replacingOccurrences(of: ".accessibilityValue(Text(since, style: .timer))", with: "")
            }
            #expect(view.range(of: timer, options: .regularExpression) == nil, "\(path)")
        }
        // The shared view is what keeps the width: its hidden h:mm:ss placeholder under the timer.
        let steady = try source("Shared/Meetings/SteadyTimerText.swift")
        #expect(steady.contains(#"Text(verbatim: "0:00:00").monospacedDigit().hidden()"#))
    }

    /// The split views count an open inspector twice: a chat column minimum of the full 380 ran all three columns off
    /// a window under 1400 pt wide (2026-11-04). The fixed minimum is what makes the sum come out at what they take.
    @Test func openDocumentsFitTheWindow() throws {
        let shell = try source("Shared/Chat/ChatShell.swift")
        #expect(shell.contains(".inspectorColumnWidth(min: ChatShell.inspectorWidth, ideal: ChatShell.inspectorWidth,"))
        #expect(shell.contains("static let inspectorWidth: CGFloat = 320"))
    }

    /// AppKit scrolled a code block by itself when a live resize ended (documents sliding open): "SELECT" lost its S.
    @Test func onlyTheOperatorScrollsACodeBlock() throws {
        #expect(try source("macOS/MessageTextView.swift").contains("override func viewDidEndLiveResize()"))
    }

    /// AppKit's floating Writing Tools tile sat on the composer's + and stayed behind outside the window.
    @Test func theTextViewsHaveNoFloatingWritingToolsTile() throws {
        #expect(try source("macOS/MacTextViews.swift").contains("textView.writingToolsBehavior = .none"))
    }

    /// Bug: at 780 the title stood 4 to 6 pt from the buttons beside it.
    @Test func theTitleKeepsItsGapFromTheToolbar() throws {
        let chrome = try source("macOS/MacChrome.swift")
        #expect(chrome.contains("column - 2 * (max(leading, trailing) + Design.Header.titleGap)"))
        // Meetings and Talk widen the right end only: subtracted from the whole column, they also shrank the title when
        // the collapsed sidebar's controls were the wider end (review of the Meetings button, 2026-11-26).
        #expect(chrome.contains("let trailing = trailingControls + CGFloat(extraButtons) * Design.Header.height"))
        #expect(try source("Shared/Design/Design.swift").contains("static let titleGap: CGFloat = 8"))
    }

    /// Bug: the blue caret stood on the first letter of the placeholder.
    @Test func thePlaceholderClearsTheCaret() throws {
        #expect(try source("macOS/MacTextViews.swift").contains("+ ComposerTextView.placeholderInset"))
    }

    /// Bug: a fence with no language had an empty header on the Mac and "text" on iOS.
    @Test func aCodeBlockHasTheSameHeaderEverywhere() throws {
        #expect(try source("macOS/MessageTextView.swift").contains("CodeColours.label(block?.language)"))
        #expect(try source("Shared/Markdown/MarkdownView.swift").contains("Text(CodeColours.label(configuration.language))"))
    }

    /// Bug: Select text's buttons sat in the sheet's system bar, white on a `canvas` sheet.
    @Test func selectTextHasItsOwnFooter() throws {
        for path in ["Shared/Chat/ChatSheets.swift", "Shared/Documents/DocumentDetailView.swift"] {
            #expect(try source(path).contains("SheetFooter {"), "\(path)")
        }
    }

    /// Bug: Settings' Unpair and Forget were tinted pills inside a row. Paused instances' Resume is text too.
    /// Review findings on the Settings panes: Done closed Settings only from the list of panes, and iOS tables took the
    /// reading typeface that the Appearance pane says they keep out of.
    /// The list's Done appears only in compact width, and on a wide iPad the empty detail has its own Done (2026-12-15).
    @Test func settingsClosesFromAnyPaneAndTablesKeepTheSystemType() throws {
        let settings = try source("Shared/Settings/SettingsView.swift")
        #expect(settings.components(separatedBy: "Button(\"Done\") { dismiss() }").count == 4)
        let markdown = try source("Shared/Markdown/MarkdownView.swift")
        let cell = try #require(markdown.range(of: ".tableCell { configuration in"))
        #expect(markdown[cell.upperBound...].prefix(400).contains("FontFamily(.system())"))
    }

    @Test("An instance's settings were one endless list in a 480 pt sheet (2026-12-03): panes in a sidebar, wide")
    func instanceSettingsArePanesInAWideSheet() throws {
        let view = try source("Shared/Settings/InstanceSettingsView.swift")
        #expect(view.contains("NavigationSplitView("))
        for pane in ["general", "model", "voice", "access", "watches", "server"] {
            #expect(view.contains("case .\(pane):"), "pane \(pane)")
        }
        #expect(view.contains(".frame(minWidth: 680, idealWidth: 780"))
        // Every pane closes the sheet, and the narrow frame the chat gave it is gone.
        #expect(view.components(separatedBy: "Button(\"Done\") { dismiss() }").count >= 3)
        #expect(!(try source("Shared/Chat/ChatScreen.swift")).contains("minWidth: 480, minHeight: 560"))
    }

    @Test("A pane change dropped what a pane's rows held: a refused edit, a running access change, a voice error")
    func instanceSettingsStateOutlivesItsPane() throws {
        let view = try source("Shared/Settings/InstanceSettingsView.swift")
        // A refused Wake interval stays with its message: the draft is the store's, not the row's.
        #expect(!view.contains("@State private var draft: String?"))
        #expect(view.contains("store.inputErrors[field] = \"Enter a whole number of minutes, 0 or more.\""))
        // A grant still saving keeps Access locked when it is opened again.
        #expect(view.contains("@State private var accessSaving = false"))
        #expect(view.contains("@Binding var saving: Bool"))
        // Clear or Accept failing after Voice was left shows its error on return.
        #expect(view.contains("@State private var voice = VoiceSettingsModel()"))
        #expect(!view.contains("@State private var rowErrors"))
        // iOS: a pane that went away is no longer the chosen one.
        #expect(view.contains("pane.flatMap { shown.contains($0) ? $0 : nil }"))
    }

    @Test func settingsActionsAreText() throws {
        let settings = try source("Shared/Settings/SettingsView.swift")
        #expect(settings.components(separatedBy: ".rowTextButton()").count == 4)
        #expect(try source("Shared/Settings/AppearancePane.swift").contains(".rowTextButton()"))
    }
}
