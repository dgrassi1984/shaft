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

    func ask(_ action: @escaping () -> Void) {
        if let leave { leave(action) } else { action() }
    }
}

extension EnvironmentValues {
    @Entry var pageChrome: PageChrome = .window
    @Entry var pageGuard: PageGuard? = nil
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
                    HStack(spacing: Design.Space.s12) {
                        Text(title)
                            .font(.headline)
                            .foregroundStyle(Color.textPrimary)
                            .lineLimit(1)
                            .truncationMode(.middle)
                            .accessibilityAddTraits(.isHeader)
                        Spacer(minLength: 0)
                        HStack(spacing: Design.Space.s8) { actions() }
                            .labelStyle(.iconOnly)
                            .buttonStyle(.borderless)
                            .menuStyle(.borderlessButton)
                            .fixedSize()
                    }
                    .padding(.horizontal, Design.Space.s12)
                    .frame(height: 40)
                    .background(Color.canvas)
                    .overlay(alignment: .bottom) { Rectangle().fill(Color.hairline).frame(height: 1) }
                }
            }
            .toolbar {
                if chrome == .window {
                    ToolbarItemGroup(placement: .primaryAction) { actions() }
                }
            }
    }
}
#endif
