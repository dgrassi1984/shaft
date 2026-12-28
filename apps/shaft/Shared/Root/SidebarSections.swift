import Combine
import Foundation
import SHAFTKit
import SwiftUI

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

/// Shows today's Co-work thread as a top-level Co-work row after Unread.
enum SidebarCowork {
    static let storageKey = "appearance.coworkToday"
    static var title: LocalizedStringKey { "Show Co-work in the sidebar" }
    static var detail: LocalizedStringKey {
        "Adds Co-work right after Unread, at the same level. It opens today's Co-work thread or starts it."
    }

    static func today(enabled: Bool? = nil, now: Date = Date()) -> CoworkToday {
        CoworkToday(enabled: enabled ?? UserDefaults.standard.bool(forKey: storageKey), now: now)
    }

    @MainActor static func rows(in store: InstancesStore, today: CoworkToday) -> [(selection: ChatSelection, thread: ThreadRow)] {
        today.rows(in: store.instances.map(\.name), threads: store.threads).map { name, thread in
            (ChatSelection(name, .thread(thread.id)), thread)
        }
    }

    @MainActor static func starter(in store: InstancesStore, today: CoworkToday) -> String? {
        today.starter(in: store.instances.map(\.name),
                      preferred: UserDefaults.standard.string(forKey: "cowork.instance"), threads: store.threads)
    }
}

/// The sidebar's Co-work row: today's Co-work thread right after Unread, at the same level as its siblings.
struct CoworkRow: View {
    let thread: ThreadRow?
    var instance: String? = nil

    var body: some View {
        HStack {
            Label("Co-work", systemImage: "person.wave.2")
            Spacer()
            if let instance {
                Text(instance).font(Design.Text.metadata).foregroundStyle(Color.textSecondary).lineLimit(1)
            }
            if let thread, ConversationStateMark.shows(state: thread.state, waiting: thread.waiting,
                                           failed: thread.failed == true) {
                ConversationStateMark(state: thread.state, waiting: thread.waiting, failed: thread.failed == true)
                    .font(.system(size: 13))
                    .scaleEffect(0.85)
            }
            if thread?.unread == true {
                Circle().fill(Color.brand).frame(width: 6, height: 6)
            }
        }
        .contentShape(Rectangle())
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(thread.map { "Co-work, " + SidebarRowLabels.thread($0) } ?? "Co-work")
        .accessibilityValue(instance ?? "")
    }
}

/// Refresh the local Co-work day even if no thread data changes.
struct SidebarDayUpdates: ViewModifier {
    @Binding var now: Date
    @Environment(\.scenePhase) private var scenePhase

    func body(content: Content) -> some View {
        content
            .onReceive(NotificationCenter.default.publisher(for: .NSCalendarDayChanged)
                .merge(with: NotificationCenter.default.publisher(for: .NSSystemTimeZoneDidChange))
                .receive(on: DispatchQueue.main)) { _ in
                    now = Date()
                }
            .onChange(of: scenePhase, initial: true) { _, phase in
                if phase == .active { now = Date() }
            }
    }
}

extension ThreadGroups {
    /// The sections as this device shows them. A view can pass the stored choices it already observes.
    static func shown(_ answer: ThreadsResponse, raw: String? = nil, styleRaw: String? = nil,
                      cowork: CoworkToday? = nil) -> ThreadGroups {
        let groups: ThreadGroups
        if ThreadListStyle.stored(styleRaw) == .latest {
            groups = .latest(answer)
        } else {
            groups = ThreadGroups(answer, hidden: SidebarSections.hidden(
                raw ?? UserDefaults.standard.string(forKey: SidebarSections.storageKey) ?? ""))
        }
        return groups.excludingCowork(in: answer, today: cowork)
    }
}
