import SwiftUI

/// One of the pages that share the window: its place, and what it may do there. One not shown stays in memory out of
/// sight, reach and VoiceOver, and under what is shown: a web view takes every file dragged over its place, drawn or not,
/// hidden or not (WebKit answers AppKit's search for a drag's destination by its frame alone), so a page kept in front of
/// the chat swallowed the files dropped on it.
struct TabPane: ViewModifier {
    let shown: Bool
    let chrome: PageChrome
    let size: CGSize
    let x: CGFloat
    let scenePhase: ScenePhase
    /// What lies over every page: the split's divider, where a dragged tab would go.
    static let above = 2.0
    /// The chat's pane is not: it draws under the toolbar.
    var clips = false

    private struct Clip: ViewModifier {
        let on: Bool
        func body(content: Content) -> some View { if on { content.clipped() } else { content } }
    }

    func body(content: Content) -> some View {
        content
            .environment(\.pageChrome, chrome)
            .environment(\.scenePhase, shown ? scenePhase : .background)
            .frame(width: size.width, height: size.height)
            .modifier(Clip(on: clips))
            .offset(x: x)
            .opacity(shown ? 1 : 0)
            .allowsHitTesting(shown)
            .accessibilityHidden(!shown)
            .zIndex(shown ? 1 : 0)
    }
}
