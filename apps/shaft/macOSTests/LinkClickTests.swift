import AppKit
import Testing

struct LinkClickTests {
    @Test func commandOpensInAWindow() {
        #expect(LinkClick.popsOut(.command))
        #expect(LinkClick.popsOut([.command, .shift]))
        #expect(!LinkClick.popsOut([]))
        #expect(!LinkClick.popsOut(.option))
        #expect(!LinkClick.popsOut(.control))
    }

    @Test func mapsDocumentAndArtifactTargets() {
        #expect(LinkClick.target("plans/outline.md") == .document("plans/outline.md"))
        #expect(LinkClick.target("notes/artifacts/example/") == .artifact("example"))
    }
}
