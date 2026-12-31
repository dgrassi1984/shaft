import SHAFTKit
import SwiftUI

/// Where a page over the detail pane puts its title and actions. On the Mac several pages live in one window (its tabs):
/// only the one on screen may fill the window's toolbar and the menus, and one beside the chat carries its own bar, as
/// the toolbar then holds the chat's.
enum PageChrome {
    /// The window's (or the navigation bar's) toolbar.
    case window
    /// A bar at the top of the page itself: the Mac's split view.
    case bar
    /// Kept in memory behind another tab: no toolbar, no menus, no shortcuts.
    case hidden
}

/// What a page asks before its tab closes or leaves the window (a deck's last edits saved, suggestions not sent yet).
@MainActor
final class PageGuard {
    var leave: ((@escaping () -> Void) -> Void)?
    /// The page holds something that goes with it (text being edited, suggestions not sent, a deck): it stays in memory
    /// whatever else is opened, and quitting asks it first.
    var holds: () -> Bool = { false }
    /// Before a quit (`QuitReview`): what the page holds is saved and it takes no more; why something would be lost, nil:
    /// nothing would. nil itself: this page has nothing to say.
    var settle: (() async -> String?)?
    /// The app stays: the page takes typing again.
    var reopen: (() -> Void)?
    /// What is being written in a sheet open over it, where it can tell.
    var writing: () -> String? = { nil }
    let turn = QuitReview.Turn()
    /// What a quit calls the page.
    var name = ""
    private var page: UUID?

    /// From here it is this page that is asked.
    func speaks(for page: UUID) { self.page = page }

    /// The page is gone, and holds nothing. Not when another speaks since: a page built again (a tab brought back at launch)
    /// appears before the one it replaces goes.
    func left(_ page: UUID) {
        guard self.page == page else { return }
        self.page = nil
        leave = nil
        holds = { false }
        settle = nil
        reopen = nil
        writing = { nil }
    }

    func ask(_ action: @escaping () -> Void) {
        if let leave { leave(action) } else { action() }
    }
}

extension EnvironmentValues {
    @Entry var pageChrome: PageChrome = .window
    @Entry var pageGuard: PageGuard? = nil
    /// Something covers the page beneath it (the phone's drawer, Settings, an iOS popout): it must not mark read.
    @Entry var pageCovered = false
    /// The window's title while a tab shows alone, said by every page kept in it: the system takes the first it finds,
    /// a hidden one's too.
    @Entry var windowTitle: String? = nil
}

extension View {
    /// A sheet that is written in: a quit from elsewhere (the Dock, an update) is refused while it is open. SwiftUI chooses
    /// by itself which sheets do that, and closes the others with what was last typed in them.
    @ViewBuilder
    func staysThroughQuit() -> some View {
        #if os(macOS)
        presentationPreventsAppTermination(true)
        #else
        self
        #endif
    }
}

#if os(macOS)
extension View {
    /// A page's actions where `pageChrome` says.
    func pageActions<Actions: View>(title: String, @ViewBuilder _ actions: @escaping () -> Actions) -> some View {
        modifier(PageActions(title: title, actions: actions))
    }
}

private struct PageActions<Actions: View>: ViewModifier {
    let title: String
    @ViewBuilder let actions: () -> Actions
    @Environment(\.pageChrome) private var chrome

    func body(content: Content) -> some View {
        content
            .safeAreaInset(edge: .top, spacing: 0) {
                if chrome == .bar {
                    PageBar(title: title, actions: actions)
                }
            }
            .toolbar {
                if chrome == .window {
                    ToolbarItemGroup(placement: .primaryAction) { actions() }
                }
            }
    }
}

/// A page's title and actions at its own top, beside another page.
struct PageBar<Actions: View>: View {
    let title: String
    @ViewBuilder let actions: () -> Actions

    var body: some View {
        // The tab already says the title: in a narrow pane it gives way, then the actions scroll, rather than run over
        // the page beside them.
        ViewThatFits(in: .horizontal) {
            HStack(spacing: Design.Space.s12) {
                Text(title)
                    .font(.headline)
                    .foregroundStyle(Color.textPrimary)
                    .lineLimit(1)
                    .truncationMode(.middle)
                    .frame(minWidth: 80, idealWidth: 80, maxWidth: .infinity, alignment: .leading)
                    .accessibilityAddTraits(.isHeader)
                buttons
            }
            buttons.frame(maxWidth: .infinity, alignment: .trailing)
            ScrollView(.horizontal) { buttons }.scrollIndicators(.never)
        }
        .padding(.horizontal, Design.Space.s12)
        .frame(height: 40)
        .background(Color.canvas)
        .overlay(alignment: .bottom) { Rectangle().fill(Color.hairline).frame(height: 1) }
    }

    private var buttons: some View {
        HStack(spacing: Design.Space.s8) { actions() }
            .labelStyle(.iconOnly)
            .buttonStyle(.borderless)
            .menuStyle(.borderlessButton)
            .fixedSize()
    }
}
#endif
