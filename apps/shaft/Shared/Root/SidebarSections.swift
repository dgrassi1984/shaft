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

/// How this device lists an instance's threads.
enum ThreadListStyle: String, CaseIterable {
    case groups, latest

    static let storageKey = "appearance.threadList"

    static func stored(_ raw: String? = nil) -> ThreadListStyle {
        ThreadListStyle(rawValue: raw ?? UserDefaults.standard.string(forKey: storageKey) ?? "") ?? .groups
    }
}

extension ThreadGroups {
    /// The sections as this device shows them. A view can pass the stored choices it already observes.
    static func shown(_ answer: ThreadsResponse, raw: String? = nil, styleRaw: String? = nil) -> ThreadGroups {
        if ThreadListStyle.stored(styleRaw) == .latest { return .latest(answer) }
        return ThreadGroups(answer, hidden: SidebarSections.hidden(
            raw ?? UserDefaults.standard.string(forKey: SidebarSections.storageKey) ?? ""))
    }
}
