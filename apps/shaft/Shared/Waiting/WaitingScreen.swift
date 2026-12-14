import SHAFTKit
import SwiftUI

/// Waiting for you (docs/app-api.md, `GET /app/v1/waiting`): everything the instances wait on the operator for, each
/// row a direct way to it: approvals, questions with choices, due reminders and Contacts messages to decide on. An open
/// conversation is not here: the instance asks nothing of him there. Opened from the sidebar and from the state under
/// an instance's name when it waits on something.
struct WaitingScreen: View {
    let client: APIClient
    @Environment(AppModel.self) private var model
    @Environment(InstancesStore.self) private var instances
    @State private var store: WaitingStore?

    var body: some View {
        Group {
            if let store {
                list(store)
            } else {
                ProgressView()
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(Color.canvas)
        .navigationTitle("Waiting for You")
        #if os(iOS)
        .navigationBarTitleDisplayMode(.inline)
        #endif
        .task(id: ObjectIdentifier(client)) {
            let store = WaitingStore(client: client)
            self.store = store
            while !Task.isCancelled {
                await store.refresh()
                try? await Task.sleep(for: .seconds(10))
            }
        }
    }

    private func list(_ store: WaitingStore) -> some View {
        ScrollView {
            VStack(alignment: .leading, spacing: Design.Space.s16) {
                if let error = store.error {
                    Label(error, systemImage: "exclamationmark.triangle")
                        .font(.footnote)
                        .foregroundStyle(Color.warning)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if !store.loaded && store.error == nil {
                    ProgressView().frame(maxWidth: .infinity)
                } else if store.loaded && store.items.isEmpty {
                    ContentUnavailableView("Nothing Is Waiting for You", systemImage: "checkmark.circle",
                                           description: Text("Approvals, questions, due reminders and Contacts messages that need you appear here."))
                }
                ForEach(WaitingItem.Kind.allCases, id: \.self) { kind in
                    let rows = store.items(kind)
                    if !rows.isEmpty { section(WaitingLabels.section(kind), note: WaitingLabels.note(kind), rows) }
                }
                if !store.otherItems.isEmpty { section("Other", note: nil, store.otherItems) }
            }
            .frame(maxWidth: 680, alignment: .leading)
            .padding(Design.Space.gutter)
            .frame(maxWidth: .infinity)
        }
        .refreshable {
            await store.refresh()
            await instances.refresh()
        }
    }

    private func section(_ title: String, note: String?, _ rows: [WaitingItem]) -> some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            Text(title).font(.headline).accessibilityAddTraits(.isHeader)
            if let note {
                Text(note)
                    .font(.footnote)
                    .foregroundStyle(Color.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            VStack(spacing: 0) {
                ForEach(rows) { item in
                    WaitingItemRow(item: item, open: action(for: item))
                    if item.id != rows.last?.id { Divider() }
                }
            }
            .background(RoundedRectangle(cornerRadius: Design.Radius.card).fill(Color.elevated))
        }
    }

    /// Where a row leads; nil for a kind this build does not know.
    private func action(for item: WaitingItem) -> (() -> Void)? {
        switch item.knownKind {
        case .approval:
            return { model.openApproval = item.itemID }
        case .reminder:
            return { model.openReminder = item.itemID }
        case .contact:
            return { model.openContacts = true }
        case .question:
            guard let chat = item.chat else { return nil }
            return {
                if let key = item.key { model.openQuestion = QuestionFocus(chat: chat, key: key) }
                model.openChat = chat
            }
        case nil:
            return nil
        }
    }
}

/// The words of the Waiting for you screen and row, in one place for both and the tests.
enum WaitingLabels {
    static func section(_ kind: WaitingItem.Kind) -> String {
        switch kind {
        case .approval: String(localized: "Approvals")
        case .question: String(localized: "Questions")
        case .reminder: String(localized: "Due Reminders")
        case .contact: String(localized: "Contacts")
        }
    }

    static func note(_ kind: WaitingItem.Kind) -> String? {
        switch kind {
        case .contact:
            String(localized: "Messages to or from a contact that need your decision.")
        default:
            nil
        }
    }

    static func symbol(_ item: WaitingItem) -> String {
        switch item.knownKind {
        case .approval: "checkmark.seal"
        case .question: "questionmark.bubble"
        case .reminder: "bell.badge"
        case .contact: "person.2"
        case nil: "circle"
        }
    }

    /// The row's second line: the instance, the item's own detail, and when it started or stops waiting.
    static func subtitle(_ item: WaitingItem, now: Date = Date()) -> String {
        var parts: [String] = []
        if let instance = item.instance { parts.append(instance) }
        if let detail = item.detail, !detail.isEmpty { parts.append(detail) }
        switch item.knownKind {
        case .approval:
            if let until = item.until { parts.append(String(localized: "expires \(SidebarStamp.text(until, now: now))")) }
        default:
            if let at = item.at { parts.append(SidebarStamp.text(at, now: now)) }
        }
        return parts.joined(separator: " · ")
    }
}

private struct WaitingItemRow: View {
    let item: WaitingItem
    let open: (() -> Void)?

    var body: some View {
        Button { open?() } label: {
            HStack(alignment: .firstTextBaseline, spacing: Design.Space.s12) {
                Image(systemName: WaitingLabels.symbol(item))
                    .foregroundStyle(Color.brand)
                    .frame(width: 22)
                VStack(alignment: .leading, spacing: 2) {
                    Text(verbatim: item.title)
                        .foregroundStyle(Color.textPrimary)
                        .lineLimit(2)
                        .fixedSize(horizontal: false, vertical: true)
                    Text(WaitingLabels.subtitle(item))
                        .font(.footnote)
                        .foregroundStyle(Color.textSecondary)
                        .lineLimit(2)
                }
                Spacer(minLength: 0)
                if open != nil {
                    Image(systemName: "chevron.right").font(.footnote).foregroundStyle(Color.textTertiary)
                }
            }
            .padding(.horizontal, Design.Space.s12)
            .padding(.vertical, Design.Space.s8)
            .frame(maxWidth: .infinity, alignment: .leading)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .disabled(open == nil)
        .accessibilityElement(children: .combine)
        .accessibilityHint(open == nil ? "" : "Opens it")
    }
}

/// The sidebar's Waiting for you row, with the count of what asks something of the operator.
struct WaitingRow: View {
    let counts: WaitingCounts?
    var open: () -> Void

    var body: some View {
        Button(action: open) {
            HStack {
                Label("Waiting for You", systemImage: "hourglass")
                Spacer()
                if let count = counts?.count, count > 0 {
                    Text("\(count)")
                        .font(.caption.weight(.semibold).monospacedDigit())
                        .foregroundStyle(Color.onAccent)
                        .padding(.horizontal, 6).padding(.vertical, 1)
                        .background(Capsule().fill(Color.danger))
                        .accessibilityLabel(count == 1 ? "1 thing waiting for you" : "\(count) things waiting for you")
                }
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }
}
