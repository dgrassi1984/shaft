import SHAFTKit
import Testing

/// A pinned row shows its artifact or document over the whole detail pane (`SidebarPlace.page`), where it used to open
/// in its instance's chat, in the side panel (2026-12-16).
struct PinnedPageTests {
    private let deck = SidebarPin(instance: "ada", slug: "plan", title: "Plan", version: "v1")
    private let doc = SidebarPin(instance: "ada", document: "notes/budget.md")

    @Test func thePinShownIsDrawnSelectedWhateverItsVersion() {
        var newer = deck
        newer.version = "v2"
        newer.title = "Plan (new)"
        #expect(SidebarPlace.page(deck).shows(newer))
        #expect(!SidebarPlace.page(deck).shows(doc))
        #expect(!SidebarPlace.chat.shows(deck))
        #expect(SidebarPlace.page(doc).page == doc)
        #expect(SidebarPlace.meetings.page == nil)
    }

    @Test func aPageClosesAnOpenContact() {
        #expect(SidebarPlace.page(deck).keeping(contact: "paolo", chosen: false) == nil)
    }

    @Test func aLinkOpensAnArtifactByItsTargetElseADocument() {
        let artifact = SidebarPin.linked("notes/artifacts/plan/", instance: "ada")
        #expect(artifact.kind == .artifact && artifact.slug == "plan" && artifact.instance == "ada")
        let other = SidebarPin.linked("notes/budget.md", instance: "ada")
        #expect(other.kind == .document && other.path == "notes/budget.md")
    }
}
