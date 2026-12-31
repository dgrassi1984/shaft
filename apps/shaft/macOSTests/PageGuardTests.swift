import Foundation
import Testing

/// Who a tab asks before it closes, or the app quits.
@MainActor
struct PageGuardTests {
    /// The bug: at launch the page of a tab brought back is built twice. The one that went took what the new one had said
    /// with it, and what was typed there was lost on a quit without a question.
    @Test func thePageThatGoesLeavesTheNewOneAsked() {
        let guardian = PageGuard(), old = UUID(), new = UUID()
        func appears(_ page: UUID) {
            guardian.speaks(for: page)
            guardian.holds = { true }
            guardian.settle = { "not saved" }
        }
        appears(old)
        appears(new)
        guardian.left(old)
        #expect(guardian.holds() && guardian.settle != nil)
        guardian.left(new)
        #expect(!guardian.holds() && guardian.settle == nil)
    }
}
