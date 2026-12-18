import Foundation
import SHAFTKit

/// Which of the sidebar's own sections (Topics, Meetings, Reminders) this device does without, from Settings →
/// Appearance: their threads are listed together under Other threads, or only in the operator's group they are in.
enum SidebarSections {
    static let storageKey = "appearance.hiddenSections"

    static func hidden(_ raw: String) -> Set<ThreadKind> {
        Set(raw.split(separator: ",").compactMap { ThreadKind(rawValue: String($0)) })
    }

    static func setting(_ kind: ThreadKind, shown: Bool, in raw: String) -> String {
        var kinds = hidden(raw)
        if shown { kinds.remove(kind) } else { kinds.insert(kind) }
        return kinds.map(\.rawValue).sorted().joined(separator: ",")
    }

    static func title(_ kind: ThreadKind) -> String {
        switch kind {
        case .topic: ThreadGroup.topics.title
        case .meeting: ThreadGroup.meetings.title
        case .reminder: ThreadGroup.reminders.title
        }
    }
}

extension ThreadGroups {
    /// The sections as this device shows them. `raw`: the stored choice, when a view already observes it.
    static func shown(_ answer: ThreadsResponse, raw: String? = nil) -> ThreadGroups {
        ThreadGroups(answer, hidden: SidebarSections.hidden(
            raw ?? UserDefaults.standard.string(forKey: SidebarSections.storageKey) ?? ""))
    }
}
