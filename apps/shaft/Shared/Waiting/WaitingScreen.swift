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
    @Environment(\.pageChrome) private var pageChrome
    #if os(macOS)
    @Environment(\.windowTitle) private var windowTitle
    #endif
    @State private var store: WaitingStore?
    /// The bulk Ignore asked for, waiting for its confirmation: days (0: every question).
    @State private var ignoringOlder: Int?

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
        #if os(macOS)
        .navigationTitle(windowTitle ?? String(localized: "Waiting for You"))
        .pageActions(title: String(localized: "Waiting for You")) {
            if let store, !store.items(.question).isEmpty {
                bulkAction(store)
            }
        }
        #else
        .navigationTitle("Waiting for You")
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            if let store, !store.items(.question).isEmpty {
                ToolbarItem(placement: .primaryAction) { bulkAction(store) }
            }
        }
        #endif
        .task(id: ObjectIdentifier(client)) {
            store = WaitingStore(client: client)
        }
        // Keep the loaded store while another tab shows.
        .task(id: pageChrome == .hidden ? nil : store.map(ObjectIdentifier.init)) {
            guard pageChrome != .hidden, let store else { return }
            while !Task.isCancelled {
                await store.refresh()
                try? await Task.sleep(for: .seconds(10))
            }
        }
    }

    private func bulkAction(_ store: WaitingStore) -> some View {
        Menu {
            Button("Ignore Questions Older Than a Day") { ignoringOlder = 1 }
            Button("Ignore Questions Older Than a Week") { ignoringOlder = 7 }
            Divider()
            Button("Ignore All Questions", role: .destructive) { ignoringOlder = 0 }
        } label: {
            Label("Ignore Questions", systemImage: "xmark.circle")
        }
        .help("Ignore questions you will not answer")
        // On the menu, so an iPad shows the confirmation beside it
        .confirmationDialog(WaitingLabels.ignoreTitle(ignoringOlder ?? 0),
                            isPresented: Binding(get: { ignoringOlder != nil },
                                                 set: { if !$0 { ignoringOlder = nil } }),
                            titleVisibility: .visible) {
            Button("Ignore", role: .destructive) {
                guard let days = ignoringOlder else { return }
                ignoringOlder = nil
                Task {
                    await store.ignore(.olderThan(days: days))
                    await instances.refresh()
                }
            }
        } message: {
            Text("""
                They leave this list and their chats. The instance is not told; \
                the questions stay in the chat history.
                """)
        }
    }

    @ViewBuilder
    private func list(_ store: WaitingStore) -> some View {
        #if os(iOS)
        // A list on iPhone and iPad, for its swipe to Ignore (the system's, which a scroll view of rows lacks).
        List {
            if let error = store.error {
                Label(error, systemImage: "exclamationmark.triangle")
                    .font(.footnote)
                    .foregroundStyle(Color.warning)
            }
            ForEach(WaitingItem.Kind.allCases, id: \.self) { kind in
                let rows = store.items(kind)
                if !rows.isEmpty { listSection(WaitingLabels.section(kind), note: WaitingLabels.note(kind), rows) }
            }
            if !store.otherItems.isEmpty { listSection("Other", note: nil, store.otherItems) }
        }
        .listStyle(.insetGrouped)
        .scrollContentBackground(.hidden)
        .overlay {
            if !store.loaded && store.error == nil {
                ProgressView()
            } else if store.loaded && store.items.isEmpty {
                empty
            }
        }
        .refreshable {
            await store.refresh()
            await instances.refresh()
        }
        #else
        scrolled(store)
        #endif
    }

    private var empty: some View {
        ContentUnavailableView("Nothing Is Waiting for You", systemImage: "checkmark.circle",
                               description: Text("Approvals, questions, due reminders and Contacts messages that need you appear here."))
    }

    #if os(iOS)
    private func listSection(_ title: String, note: String?, _ rows: [WaitingItem]) -> some View {
        Section {
            ForEach(rows) { item in
                WaitingItemRow(item: item, open: action(for: item), ignore: ignore(item))
                    .listRowInsets(EdgeInsets())
                    .listRowBackground(Color.elevated)
                    .swipeActions(edge: .trailing) {
                        if let ignore = ignore(item) {
                            Button("Ignore", systemImage: "xmark.circle", role: .destructive, action: ignore)
                        }
                    }
            }
        } header: {
            Text(title)
        } footer: {
            if let note { Text(note) }
        }
    }
    #endif

    private func scrolled(_ store: WaitingStore) -> some View {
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
                    empty.frame(maxWidth: .infinity)     // the leading stack would put it on the left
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
                    WaitingItemRow(item: item, open: action(for: item), ignore: ignore(item))
                    if item.id != rows.last?.id { Divider() }
                }
            }
            .background(RoundedRectangle(cornerRadius: Design.Radius.card).fill(Color.elevated))
        }
    }

    /// A question's Ignore: archived as the operator's dismissal. Other kinds have their own actions where they lead.
    private func ignore(_ item: WaitingItem) -> (() -> Void)? {
        guard item.knownKind == .question, let store else { return nil }
        return {
            Task {
                await store.ignore(.questions([item.itemID]))
                await instances.refresh()
            }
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
    /// The bulk Ignore's confirmation: 0 days is every question.
    static func ignoreTitle(_ days: Int) -> String {
        switch days {
        case 0: String(localized: "Ignore all questions?")
        case 1: String(localized: "Ignore questions older than a day?")
        case 7: String(localized: "Ignore questions older than a week?")
        default: String(localized: "Ignore questions older than \(days) days?")
        }
    }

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
    /// Ignore (questions only): a button beside the row and the row's menu; on iPhone and iPad also a swipe (the list's).
    var ignore: (() -> Void)? = nil
    var body: some View { row }

    private var row: some View {
        HStack(spacing: 0) {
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
                .padding(.leading, Design.Space.s12)
                .padding(.trailing, ignore == nil ? Design.Space.s12 : Design.Space.s4)
                .padding(.vertical, Design.Space.s8)
                .frame(maxWidth: .infinity, alignment: .leading)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .disabled(open == nil)
            .accessibilityElement(children: .combine)
            .accessibilityHint(open == nil ? "" : "Opens it")
            if let ignore {
                Button(action: ignore) {
                    Image(systemName: "xmark")
                        .font(.footnote.weight(.semibold))
                        .foregroundStyle(Color.textSecondary)
                        .frame(width: 32, height: 32)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .padding(.trailing, Design.Space.s8)
                .accessibilityLabel("Ignore")
                .help("Ignore this question: it leaves this list and its chat")
            }
        }
        .contextMenu {
            if let open { Button("Open", action: open) }
            if let ignore { Button("Ignore", systemImage: "xmark.circle", role: .destructive, action: ignore) }
        }
        .accessibilityActions {
            if let ignore { Button("Ignore", action: ignore) }
        }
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
