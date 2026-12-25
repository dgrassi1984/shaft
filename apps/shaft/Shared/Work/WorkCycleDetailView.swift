import SwiftUI
import SHAFTKit

struct WorkCycleDetailView: View {
    let item: WorkLiveItem
    let store: WorkStore
    let showInstance: Bool
    let showWork: (WorkKey) -> Void

    @Environment(InstancesStore.self) private var instances
    @State private var lastKnown: WorkLiveItem?

    var body: some View {
        let previous = lastKnown ?? item
        let status = store.cycle(previous)
        let current: WorkLiveItem? = switch status {
        case .live(let live), .filed(let live, _): live
        case .ended: nil
        }
        let goal = current.flatMap { $0.goal.isEmpty ? nil : $0.goal } ?? previous.goal
        let since = current?.since ?? previous.since
        ScrollView {
            VStack(alignment: .leading, spacing: Design.Space.s20) {
                VStack(alignment: .leading, spacing: Design.Space.s4) {
                    HStack(alignment: .firstTextBaseline, spacing: Design.Space.s8) {
                        Text(verbatim: goal.isEmpty ? String(localized: "Choosing what to do") : goal)
                            .font(.title2.bold())
                            .foregroundStyle(Color.textPrimary)
                            .fixedSize(horizontal: false, vertical: true)
                        if showInstance {
                            Text(item.instance)
                                .font(Design.Text.metadata)
                                .foregroundStyle(Color.textSecondary)
                                .padding(.horizontal, 6)
                                .padding(.vertical, 2)
                                .pill()
                        }
                    }
                    if let current {
                        WorkLiveStatusView(instance: item.instance, since: since, paused: current.paused)
                    } else {
                        Text("This cycle has ended.")
                            .font(.subheadline)
                            .foregroundStyle(Color.textSecondary)
                        if let since {
                            Text("Started \(WorkStamp.event(since))")
                                .font(.subheadline)
                                .foregroundStyle(Color.textSecondary)
                        }
                    }
                }
                if case .filed(_, let entry) = status {
                    WorkDetailSection("Work") {
                        Text(verbatim: entry.row.displayTitle)
                            .foregroundStyle(Color.textPrimary)
                        Button("Show Work") { showWork(entry.key) }
                            .buttonStyle(.bordered)
                    }
                } else if let key = (current ?? previous).workKey {
                    // Filed under a work the list leaves out, such as one no longer followed.
                    Button("Show Work") { showWork(key) }
                        .buttonStyle(.bordered)
                } else if current != nil {
                    Text("Not part of a listed work yet. It may still be sorted, or be the instance's own upkeep.")
                        .font(.subheadline)
                        .foregroundStyle(Color.textSecondary)
                }
                if current != nil, let now = instances.instances.first(where: { $0.name == item.instance })?.brief?.now,
                   !now.isEmpty, now != goal {
                    WorkDetailSection("Now") {
                        Text(verbatim: now)
                            .foregroundStyle(Color.textPrimary)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
            }
            .padding(Design.Space.gutter)
            .frame(maxWidth: Design.measure, alignment: .leading)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .uxScreen("work.cycle")
        .background(Color.canvas)
        .onChange(of: current, initial: true) {
            guard var current else { return }
            current.goal = goal
            current.since = since
            lastKnown = current
        }
    }
}

struct WorkLiveStatusView: View {
    let instance: String
    let since: Date?
    let paused: Bool

    private var line: Text {
        if paused {
            Text("Paused while \(instance) replies in a conversation. It continues after the reply.")
        } else if let since {
            Text("In progress since \(since.formatted(date: .omitted, time: .shortened))")
        } else {
            Text("In progress")
        }
    }

    var body: some View {
        line
            .font(.subheadline)
            .foregroundStyle(Color.textSecondary)
            .fixedSize(horizontal: false, vertical: true)
    }
}

struct WorkDetailSection<Content: View>: View {
    let title: LocalizedStringKey
    let content: Content

    init(_ title: LocalizedStringKey, @ViewBuilder content: () -> Content) {
        self.title = title
        self.content = content()
    }

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            Text(title)
                .font(.footnote.weight(.semibold))
                .foregroundStyle(Color.textSecondary)
                .accessibilityAddTraits(.isHeader)
            content
        }
    }
}
