import SHAFTKit
import SwiftUI

extension SidebarPlace {
    /// The sections that can have a tab, by the name kept for them.
    private static let named: [(name: String, place: SidebarPlace)] = [
        ("unread", .unread), ("work", .work), ("approvals", .approvals), ("contacts", .contacts),
        ("calendar", .calendar), ("artifacts", .artifacts), ("archive", .archive),
        ("reminders", .reminders), ("meetings", .meetings),
    ]

    init?(tabName: String) {
        if tabName == "waiting" || tabName == "commitments" {
            self = .work
            return
        }
        guard let place = Self.named.first(where: { $0.name == tabName })?.place else { return nil }
        self = place
    }

    var content: TabPageContent? { Self.named.first { $0.place == self }.map { .place($0.name) } }

    var title: String {
        switch self {
        case .chat, .page: String(localized: "Chat")
        case .meetings: String(localized: "Meetings")
        case .reminders: String(localized: "Reminders")
        case .approvals: String(localized: "Approvals")
        case .contacts: String(localized: "Contacts")
        case .work: String(localized: "Work")
        case .unread: String(localized: "Unread")
        case .calendar: String(localized: "Calendar")
        case .artifacts: String(localized: "Artifacts")
        case .archive: String(localized: "Archive", table: "DocumentArchive")
        }
    }

    /// As its sidebar row draws it.
    var symbol: String {
        switch self {
        case .chat, .page: "bubble.left.and.bubble.right"
        case .meetings: "waveform"
        case .reminders: "bell"
        case .approvals: "checkmark.seal"
        case .contacts: "person.2"
        case .work: "checklist"
        case .unread: "tray"
        case .calendar: "calendar"
        case .artifacts: "square.on.square"
        case .archive: "archivebox"
        }
    }
}

extension TabPageContent {
    /// The sidebar's section it shows.
    var place: SidebarPlace? {
        if case .place(let name) = self { return SidebarPlace(tabName: name) }
        return nil
    }

    /// Whether it can leave for a window of its own: chats and the sidebar's other sections have none.
    var hasWindow: Bool { thread == nil && (place == nil || place == .meetings) }
}

extension MacState {
    /// Show a section: in its tab when it has one, else in the first tab, as a row of the sidebar does.
    func reveal(_ chosen: SidebarPlace) {
        if chosen == .work { workVisit = WorkVisit(revision: workVisit.revision + 1) }
        if let content = chosen.content, tabs.model.tabs.contains(where: { $0.id == content.id }) {
            tabs.model.select(content.id)
        } else {
            place = chosen
        }
    }

    /// Whether a section is in sight, in the first tab, a tab of its own or beside the chat.
    func onScreen(_ section: SidebarPlace) -> Bool {
        (tabs.model.homeVisible && place == section) || section.content.map { tabs.model.visible.contains($0.id) } == true
    }

    /// A section that is no longer there: the first tab goes back to its chat, whatever tab is in front, and its own closes,
    /// not to be opened again.
    func leave(_ section: SidebarPlace) {
        if place == section {
            let selected = tabs.model.selected
            place = .chat                                    // which also goes to the first tab
            tabs.model.select(selected)
        }
        guard let content = section.content else { return }
        if tabs.model.tabs.contains(where: { $0.id == content.id }) { tabs.close(content.id) }
        tabs.model.forget(content.id)
    }

    /// A sidebar row's click: with Command held, a tab behind.
    func choose(_ chosen: SidebarPlace) {
        if LinkWindows.click == .background { openInTab(chosen, background: true) } else { show(chosen) }
    }

    func openInTab(_ chosen: SidebarPlace, background: Bool = false) {
        if chosen == .work { workVisit = WorkVisit(revision: workVisit.revision + 1) }
        guard let content = chosen.content else { return }
        // One screen for each section: the first tab goes back to its chat before the section it shows gets a tab.
        // The section being looked at becomes the tab in front: sent behind, it would go from under the operator.
        let background = background && !(place == chosen && tabs.model.homeVisible)
        if place == chosen {
            let selected = tabs.model.selected
            place = .chat                                    // which also goes to the first tab
            if background { tabs.model.select(selected) }
        }
        openTab(content, title: chosen.title, background: background)
    }
}

/// Contacts in a tab: the conversation opened over the list is this tab's, not the first tab's.
struct ContactsTab: View {
    let instances: InstancesStore
    let isDemo: Bool
    @Environment(ContactsStore.self) private var contacts
    @State private var opened: String?

    var body: some View {
        NavigationStack {
            ContactsScreen(instances: instances, isDemo: isDemo, opened: $opened)
                .navigationDestination(item: $opened) { id in
                    ContactDestination(id: id, instances: instances, isDemo: isDemo)
                        .environment(contacts)
                }
        }
    }
}
