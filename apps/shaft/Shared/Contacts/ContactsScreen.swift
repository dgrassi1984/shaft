import SHAFTKit
import SwiftUI

struct ContactsPolling<Content: View>: View {
    @State private var store: ContactsStore
    @Environment(\.scenePhase) private var scenePhase
    @ViewBuilder let content: () -> Content

    init(client: APIClient, @ViewBuilder content: @escaping () -> Content) {
        _store = State(initialValue: ContactsStore(client: client))
        self.content = content
    }

    private var interval: Duration? { scenePhase == .active ? store.pollInterval : nil }

    var body: some View {
        content()
            .environment(store)
            .task(id: interval) {
                guard let interval else { return }
                while !Task.isCancelled {
                    await store.refresh()
                    do { try await Task.sleep(for: interval) } catch { return }
                }
            }
    }
}

struct ContactsRow: View {
    let waiting: Int
    let open: () -> Void

    var body: some View {
        Button(action: open) {
            HStack {
                Label("Contacts", systemImage: "person.2")
                Spacer()
                if waiting > 0 {
                    Text("\(waiting)")
                        .font(.caption.weight(.semibold).monospacedDigit())
                        .foregroundStyle(Color.onAccent)
                        .padding(.horizontal, 6).padding(.vertical, 1)
                        .background(Capsule().fill(Color.danger))
                        .accessibilityLabel("\(waiting) waiting")
                }
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityElement(children: .combine)
    }
}

/// Contacts (docs/app-api.md §25), shown in the main window's detail pane from the sidebar's Contacts row (pushed on the
/// phone). Laid out as Reminders: what needs the operator first, then the connections, the pairings under way and the
/// ended ones, each a card of rows. A connection opens its conversation; a pairing or an ended contact opens its details,
/// where the link, the code or the reason is. An ended contact can be invited again from its row.
/// A contact's conversation, pushed over Contacts.
struct ContactDestination: View {
    let id: String
    let instances: InstancesStore
    let isDemo: Bool
    @Environment(ContactsStore.self) private var store

    var body: some View {
        if let contact = store.response?.contacts.first(where: { $0.id == id }) {
            ContactConversation(contact: contact, instances: instances, isDemo: isDemo)
                .environment(store)
                .id(id)
        } else {
            MarkMessage("Contact Unavailable", message: Text("This contact is no longer in the list."))
        }
    }
}

struct ContactsScreen: View {
    let instances: InstancesStore
    let isDemo: Bool
    /// The contact whose conversation is open, when the screen's host pushes it (`ContactDestination`) and must be able
    /// to close it (iPad: another destination chosen in the sidebar); else the screen's own.
    var opened: Binding<String?>? = nil
    @Environment(ContactsStore.self) private var store
    @State private var ownSelected: String?
    private var selection: Binding<String?> { opened ?? $ownSelected }
    private var selected: String? {
        get { selection.wrappedValue }
        nonmutating set { selection.wrappedValue = newValue }
    }
    @State private var sheet: SheetRoute?
    @State private var reinviting: Contact?

    private struct SheetRoute: Identifiable {
        let route: ContactSheetRoute
        var id: ContactSheetRoute { route }
    }

    private var contacts: [Contact] {
        (store.response?.contacts ?? []).sorted {
            if $0.lastAt != $1.lastAt { return ($0.lastAt ?? .distantPast) > ($1.lastAt ?? .distantPast) }
            return $0.name.localizedStandardCompare($1.name) == .orderedAscending
        }
    }

    /// Each contact in one section: what waits for the operator first, whatever its state.
    private func needs(_ contact: Contact) -> Bool { (contact.waiting ?? 0) > 0 || contact.state == .compare }
    private var needsYou: [Contact] { contacts.filter(needs) }
    private var connected: [Contact] {
        contacts.filter { !needs($0) && ($0.state == .active || $0.state == .blocked) }
    }
    private var pairing: [Contact] { contacts.filter { !needs($0) && $0.state.isPairing } }
    private var ended: [Contact] { contacts.filter { !needs($0) && ($0.state == .ended || $0.state == .unknown) } }

    private var canInvite: Bool {
        store.response?.ready == true && store.response?.canInvite == true && !store.busy && !isDemo
    }

    var body: some View {
        content
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .background(Color.canvas)
            .navigationTitle("Contacts")
            #if os(iOS)
            .navigationBarTitleDisplayMode(.inline)
            #elseif os(macOS)
            .navigationSubtitle(subtitle)
            #endif
            .toolbar {
                ToolbarItemGroup(placement: .primaryAction) {
                    #if os(macOS)
                    Button { Task { await store.refresh() } } label: { Label("Refresh", systemImage: "arrow.clockwise") }
                    #endif
                    Menu {
                        addActions
                    } label: {
                        Label("Add Contact", systemImage: "plus")
                    }
                    .menuIndicator(.hidden)
                }
            }
            .navigationDestination(item: opened == nil ? $ownSelected : .constant(nil)) { id in
                ContactDestination(id: id, instances: instances, isDemo: isDemo)
            }
            .sheet(item: $sheet, onDismiss: { Task { await store.refresh() } }) { item in
                ContactsSettingsPane(instances: instances, isDemo: isDemo, initialRoute: item.route) { sheet = nil }
            }
            .alert("Invite \(reinviting?.name ?? "") Again?", isPresented: Binding(get: { reinviting != nil },
                set: { if !$0 { reinviting = nil } }), presenting: reinviting) { contact in
                Button("Cancel", role: .cancel) {}
                Button("Invite Again") { Task { await inviteAgain(contact) } }
            } message: { _ in
                Text("This makes a new invitation with the same name, instance and topics, and removes the ended contact with its earlier messages.")
            }
            .task { await store.refresh() }
    }

    @ViewBuilder
    private var addActions: some View {
        Button("Invite…", systemImage: "envelope") { sheet = SheetRoute(route: .invite) }
            .disabled(!canInvite)
        Button("Paste Invitation Link…", systemImage: "link") { sheet = SheetRoute(route: .paste) }
            .disabled(isDemo)
    }

    @ViewBuilder
    private var content: some View {
        if let error = store.loadError, contacts.isEmpty {
            MarkMessage("Contacts Unavailable", message: Text(verbatim: error)) {
                Button("Try Again") { Task { await store.refresh() } }.buttonStyle(ProminentAction())
            }
        } else if store.response == nil {
            ProgressView("Loading Contacts…")
        } else if contacts.isEmpty && store.response?.ready != false && store.response?.stopped != true {
            emptyState
        } else {
            list
        }
    }

    private var emptyState: some View {
        ContentUnavailableView {
            Label("No Contacts", systemImage: "person.2")
        } description: {
            Text(store.response?.canInvite == false
                 ? "A contact connects one of your instances to another person's. This server has no mailbox, so it cannot make invitations, but it can accept one."
                 : "A contact connects one of your instances to another person's, on their own Mac. Invite someone, or paste the link they sent you.")
        } actions: {
            if store.response?.canInvite != false {
                Button("Invite…") { sheet = SheetRoute(route: .invite) }
                    .buttonStyle(.borderedProminent)
                    .disabled(!canInvite)
            }
            Button("Paste Invitation Link…") { sheet = SheetRoute(route: .paste) }
                .disabled(isDemo)
        }
    }

    // MARK: - List

    @ViewBuilder
    private var notices: some View {
        if let response = store.response {
            if response.stopped {
                notice("Contacts is on hold: nothing is sent or received.", systemImage: "pause.circle", tint: .warning) {
                    Button("Resume") { Task { await store.apply { try await $0.stopContacts(false) } } }
                        .disabled(store.busy || isDemo)
                }
            }
            if !response.ready {
                VStack(alignment: .leading, spacing: Design.Space.s8) {
                    ContactSetupRows(store: store)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(Design.Space.s12)
                .elevatedBlock()
            }
        }
        if let error = store.loadError {
            notice(error, systemImage: "exclamationmark.triangle", tint: .warning) { EmptyView() }
        }
        if sheet == nil, let error = store.actionError {
            notice(error, systemImage: "exclamationmark.triangle", tint: .warning) { EmptyView() }
        }
    }

    private func notice<Action: View>(_ text: String, systemImage: String, tint: Color,
                                      @ViewBuilder action: () -> Action) -> some View {
        HStack(spacing: Design.Space.s12) {
            Label(text, systemImage: systemImage)
                .font(.callout)
                .foregroundStyle(tint)
                .frame(maxWidth: .infinity, alignment: .leading)
            action()
        }
        .padding(Design.Space.s12)
        .background(tint.opacity(0.10), in: RoundedRectangle(cornerRadius: Design.Radius.card))
    }

    private var list: some View {
        #if os(macOS)
        ScrollView {
            LazyVStack(alignment: .leading, spacing: Design.Space.s24) {
                notices
                section("Needs You", needsYou, tint: .danger)
                section("Contacts", connected)
                section("Pairing", pairing)
                section("Ended", ended, tint: .textSecondary)
            }
            .frame(maxWidth: 680, alignment: .leading)
            .padding(Design.Space.gutter)
            .frame(maxWidth: .infinity)
        }
        #else
        List {
            Section { notices }
                .listRowBackground(Color.clear)
                .listRowInsets(EdgeInsets())
            section("Needs You", needsYou)
            section("Contacts", connected)
            section("Pairing", pairing)
            section("Ended", ended)
        }
        .listStyle(.insetGrouped)
        .scrollContentBackground(.hidden)
        .refreshable { await store.refresh() }
        #endif
    }

    #if os(macOS)
    @ViewBuilder
    private func section(_ title: LocalizedStringKey, _ rows: [Contact], tint: Color = .textPrimary) -> some View {
        if !rows.isEmpty {
            let card = RoundedRectangle(cornerRadius: Design.Radius.card)
            VStack(alignment: .leading, spacing: Design.Space.s8) {
                HStack(spacing: Design.Space.s8) {
                    Text(title).font(.headline).foregroundStyle(tint)
                    Text(rows.count.formatted())
                        .font(.subheadline.monospacedDigit()).foregroundStyle(Color.textSecondary)
                }
                .accessibilityElement(children: .combine)
                .accessibilityAddTraits(.isHeader)
                VStack(spacing: 0) {
                    ForEach(rows) { contact in
                        if contact.id != rows.first?.id {
                            Divider().overlay(Color.hairline).padding(.leading, 60)
                        }
                        row(contact)
                            .padding(.horizontal, Design.Space.s12)
                            .padding(.vertical, Design.Space.s8 + 2)
                    }
                }
                .background(Color.elevated, in: card)
                .clipShape(card)
                .overlay { card.stroke(Color.hairline, lineWidth: 0.5).allowsHitTesting(false) }
            }
        }
    }
    #else
    @ViewBuilder
    private func section(_ title: LocalizedStringKey, _ rows: [Contact]) -> some View {
        if !rows.isEmpty {
            Section {
                ForEach(rows) { contact in
                    row(contact).listRowBackground(Color.elevated)
                }
            } header: {
                Text(title)
            }
        }
    }
    #endif

    private func row(_ contact: Contact) -> some View {
        HStack(spacing: Design.Space.s12) {
            Button { open(contact) } label: {
                ContactRow(contact: contact, showsChevron: !contact.state.canInviteAgain)
            }
            .buttonStyle(.plain)
            .accessibilityHint(opensConversation(contact) ? "Opens the conversation." : "Opens the contact's details.")
            if contact.state.canInviteAgain {
                Button("Invite Again") { askToInviteAgain(contact) }
                    .buttonStyle(.bordered)
                    .controlSize(.small)
                    .disabled(!canInvite)
            }
        }
        .contextMenu {
            if opensConversation(contact) {
                Button("Open Conversation", systemImage: "bubble.left.and.bubble.right") { selected = contact.id }
            }
            Button("Details…", systemImage: "info.circle") { sheet = SheetRoute(route: .contact(contact.id)) }
            if contact.state.canInviteAgain {
                Button("Invite Again…", systemImage: "arrow.clockwise") { askToInviteAgain(contact) }
                    .disabled(!canInvite)
            }
        }
    }

    /// A connection, or an ended contact with messages to read before inviting it again, opens its conversation; a
    /// pairing, or an ended one with none, its details.
    private func opensConversation(_ contact: Contact) -> Bool {
        contact.state == .active || contact.state == .blocked || contact.lastAt != nil
    }

    private func open(_ contact: Contact) {
        if opensConversation(contact) {
            selected = contact.id
        } else {
            sheet = SheetRoute(route: .contact(contact.id))
        }
    }

    /// A pairing that never completed has nothing to lose: invite at once. A connection that ended asks first, since
    /// its earlier messages go with it.
    private func askToInviteAgain(_ contact: Contact) {
        if contact.lastAt == nil {
            Task { await inviteAgain(contact) }
        } else {
            reinviting = contact
        }
    }

    private func inviteAgain(_ contact: Contact) async {
        // Show the new link unless the operator opened something else while the mailbox answered.
        if let fresh = await store.reinvite(contact), sheet == nil, selected == nil {
            sheet = SheetRoute(route: .contact(fresh.id))
        }
    }

    #if os(macOS)
    private var subtitle: String {
        guard store.response != nil else { return "" }
        let linked = contacts.filter { $0.state == .active || $0.state == .blocked }.count
        let pairs = contacts.filter(\.state.isPairing).count
        let waiting = store.waiting
        return [linked > 0 ? String(localized: "\(linked) connected") : nil,
                waiting > 0 ? String(localized: "\(waiting) waiting") : nil,
                pairs > 0 ? String(localized: "\(pairs) pairing") : nil].compactMap { $0 }.joined(separator: " · ")
    }
    #endif
}
