import Foundation
import Testing

/// Bug (2026-12-16): Unread's "All Caught Up" sat on the left of the pane on the Mac and iPad. A ContentUnavailableView
/// is only as wide as its text, and the screen's stack is leading-aligned across the column, so the view hugged the
/// column's left edge instead of the pane's centre. Each empty state that lives in such a stack spans the column
/// (`.frame(maxWidth: .infinity)`) and so centres itself; this pins the ones that drew off-centre.
struct EmptyStateCenteringTests {
    /// The file under apps/shaft/Shared and the empty state's first line there.
    private static let emptyStates: [(file: String, marker: String)] = [
        ("Unread/UnreadScreen.swift", "ContentUnavailableView(\"All Caught Up\""),
        ("Work/WorkScreen.swift", "if !rows && state.confirmed && !instanceListPending && instanceListError == nil {\n            emptyState"),
        ("Approvals/ApprovalsScreen.swift", "ContentUnavailableView(\"No Approvals\""),
        ("Calendar/CalendarScreen.swift", "ContentUnavailableView(\"No Events\""),
        ("Calendar/CalendarScreen.swift", "CalendarNoAccountView { access = true }"),
        ("Reminders/RemindersScreen.swift", "if store.listRead.isEmpty(hasRows: hasRows) {"),
        ("Root/WhatsNew.swift", "ContentUnavailableView(\"No release notes yet\""),
    ]

    @Test func emptyStatesInLeadingStacksSpanTheColumn() throws {
        let shared = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
            .appending(path: "Shared")
        for (file, marker) in Self.emptyStates {
            let source = try String(contentsOf: shared.appending(path: file), encoding: .utf8)
            let range = try #require(source.range(of: marker), "\(file): empty state not found: \(marker)")
            // The view's own statement: its first lines up to the modifier.
            let tail = source[range.lowerBound...].split(separator: "\n", omittingEmptySubsequences: false)
                .prefix(4).joined(separator: "\n")
            #expect(tail.contains(".frame(maxWidth: .infinity)"),
                    "\(file): the empty state is not framed to the column's width, so it draws on the left")
        }
    }
}
