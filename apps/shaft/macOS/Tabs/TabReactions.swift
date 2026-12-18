import AppKit
import SHAFTKit
import SwiftUI

/// What the main window does as its tabs change: the side panels and the page beside the chat give way to each other, the
/// keyboard goes with the tab in use, the dots are asked for, and ⌘T's picker shows.
struct TabReactions: ViewModifier {
    let state: MacState
    let store: InstancesStore
    /// Someone can see the dots.
    let follows: Bool
    let fitColumns: () -> Void

    func body(content: Content) -> some View {
        content
            .onChange(of: state.tabs.splitShown ? state.tabs.model.beside : nil, initial: true) { _, beside in
                // Only the two on screen: a thread behind keeps its panel for when it shows again.
                state.shell.sharesWindow = beside != nil
                if beside != nil { state.shell.screen?.showDocuments = false }
                for (id, shell) in state.tabs.shells {
                    shell.sharesWindow = id == beside
                    if id == beside { shell.screen?.showDocuments = false }
                }
                fitColumns()
            }
            .onChange(of: state.tabs.model.selected) {
                state.settlePaneFocus()
                state.followThreadTabs()                         // one that ended while it was in use goes once left
            }
            .onChange(of: state.tabs.model.visible) {
                // The page left behind may have held the keyboard.
                guard !state.tabs.model.homeVisible else { return }
                NSApp.windows.first(where: MacRoot.isMain)?.makeFirstResponder(nil)
                state.focusComposer()                            // a thread's tab
            }
            .onChange(of: state.tabs.model.homeVisible) { _, visible in
                fitColumns()
                // What is typed goes to the tab on screen, never to the chat's composer behind it.
                if visible { state.focusComposer() }
            }
            // Asked again at each change of tab: what the one left behind looked like is what its dot is told from.
            .task(id: follows ? state.tabs.model.visible + [""] : []) {
                guard follows else { return }
                while !Task.isCancelled {
                    await state.followTabs()
                    do { try await Task.sleep(for: .seconds(10)) } catch { return }
                }
            }
            .overlay {
                if state.tabs.picking {
                    // A click anywhere else closes it, as Spotlight.
                    Color.black.opacity(0.001).onTapGesture { state.tabs.picking = false }.accessibilityHidden(true)
                    QuickOpenPanel(store: store, recent: state.tabs.recent, open: { choice, background in
                        state.tabs.picking = false
                        switch choice {
                        // ⌘T is for a new tab: a thread opens in one. Main is the first tab's.
                        case .chat(let chosen): state.openInTab(chosen, background: background)
                        case .place(let place): state.openInTab(place, background: background)
                        case .content(let content, let title): state.openTab(content, title: title, background: background)
                        }
                    }, close: { state.tabs.picking = false })
                }
            }
    }
}
