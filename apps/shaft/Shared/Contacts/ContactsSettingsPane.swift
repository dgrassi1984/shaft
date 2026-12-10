import SHAFTKit
import SwiftUI

enum ContactSheetRoute: Hashable {
    case invite, paste, accept(ContactInvitationLink), contact(String)
}

@MainActor
@Observable
final class ContactsStore {
    let client: APIClient
    private(set) var response: ContactsResponse?
    private(set) var refreshing = false
    private(set) var busy = false
    private(set) var loadError: String?
    var actionError: String?
    private var etag: String?
    private var writeRevision = 0
    private var reads = 0

    init(client: APIClient) {
        self.client = client
    }

    var pollInterval: Duration? {
        if response?.contacts.contains(where: { $0.state.isPairing }) == true { return .seconds(3) }
        if response?.settingUp == true { return .seconds(1) }
        return .seconds(30)
    }

    func refresh() async {
        guard !busy else { return }
        // The newest read wins. One that waited for an earlier read would end with nothing when the pane is built
        // again and the earlier read's task is cancelled.
        reads += 1
        let read = reads
        refreshing = true
        defer { if read == reads { refreshing = false } }
        let revision = writeRevision
        do {
            let result = try await client.contacts(etag: etag)
            guard !Task.isCancelled, revision == writeRevision, read == reads else { return }
            if case let .value(answer, tag) = result {
                response = answer
                etag = tag
            }
            loadError = nil
        } catch {
            guard !Task.isCancelled, revision == writeRevision, read == reads else { return }
            let api = APIError.from(error)
            loadError = api?.status == 404
                ? String(localized: "Contacts needs a newer SHAFT server. Update it in Settings → Server.")
                : api?.message ?? error.localizedDescription
        }
    }

    func apply(_ action: (APIClient) async throws -> ContactsResponse) async -> ContactsResponse? {
        guard !busy else { return nil }
        writeRevision += 1
        busy = true
        actionError = nil
        defer { busy = false }
        do {
            let answer = try await action(client)
            response = answer
            etag = nil
            loadError = nil
            return answer
        } catch {
            actionError = APIError.from(error)?.message ?? error.localizedDescription
            return nil
        }
    }
}

struct ContactsSettingsPane: View {
    let instances: InstancesStore
    let isDemo: Bool
    let close: (() -> Void)?
    @State private var store: ContactsStore
    @State private var route: ContactSheetRoute?
    @Environment(\.scenePhase) private var scenePhase
    #if DEBUG
    @Environment(\.contactsDevRequest) private var devRequest
    #endif

    init(instances: InstancesStore, isDemo: Bool, initialRoute: ContactSheetRoute? = nil,
         close: (() -> Void)? = nil) {
        self.instances = instances
        self.isDemo = isDemo
        self.close = close
        _store = State(initialValue: ContactsStore(client: instances.client))
        _route = State(initialValue: initialRoute)
    }

    private var instanceNames: [String] {
        Set(instances.instances.map(\.name) + instances.paused.map(\.name)).sorted()
    }

    private var pollInterval: Duration? {
        guard scenePhase != .background else { return nil }
        return store.pollInterval
    }

    var body: some View {
        Group {
            if close != nil, let route {
                sheet(route)
            } else {
                pane
                    .sheet(isPresented: Binding(get: { route != nil }, set: { if !$0 { show(nil) } })) {
                        if let route { sheet(route) }
                    }
            }
        }
        .task { await store.refresh() }
        .task(id: pollInterval) {
            guard let interval = pollInterval else { return }
            while !Task.isCancelled {
                do { try await Task.sleep(for: interval) } catch { return }
                await store.refresh()
            }
        }
        #if DEBUG
        .onChange(of: devRequest?.revision, initial: true) {
            guard let devRequest, close == nil else { return }
            show(devRequest.route)
        }
        #endif
    }

    private var pane: some View {
        Group {
            if let response = store.response {
                Section {
                    Toggle("Stop All", isOn: Binding(get: { response.stopped }, set: { stopped in
                        Task { await store.apply { try await $0.stopContacts(stopped) } }
                    }))
                    .disabled(store.busy || isDemo)
                } header: {
                    Text("Contacts")
                } footer: {
                    Text("This puts every contact on hold. Nothing is sent or received until you switch it off.")
                        .foregroundStyle(Color.textSecondary)
                }
                .listRowBackground(Color.elevated)
            }

            Section {
                if let response = store.response {
                    if !response.ready {
                        ContactSetupRows(store: store)
                    }
                    if response.contacts.isEmpty {
                        Text("A contact connects your instance to another person's instance on their own Mac.")
                            .foregroundStyle(Color.textSecondary)
                    }
                    ForEach(response.contacts) { contact in
                        Button {
                            show(.contact(contact.id))
                        } label: {
                            HStack {
                                VStack(alignment: .leading, spacing: Design.Space.s4) {
                                    Text(contact.name)
                                    Text(contact.instance).foregroundStyle(Color.textSecondary)
                                    Text(contact.state.label).foregroundStyle(Color.textSecondary)
                                }
                                Spacer(minLength: Design.Space.s8)
                                Image(systemName: "chevron.right")
                                    .font(.footnote.weight(.semibold))
                                    .foregroundStyle(Color.textSecondary)
                                    .accessibilityHidden(true)
                            }
                            .contentShape(Rectangle())
                            .accessibilityElement(children: .combine)
                        }
                        .rowTextButton()
                    }
                } else if store.loadError == nil {
                    ProgressView("Checking server…")
                }
                if let error = store.loadError {
                    Text(error).foregroundStyle(Color.warning)
                    Button("Try Again") { Task { await store.refresh() } }.disabled(store.refreshing || store.busy)
                }
                if route == nil, let error = store.actionError {
                    Text(error).foregroundStyle(Color.warning)
                }
            } header: {
                if store.response == nil { Text("Contacts") }
            }
            .listRowBackground(Color.elevated)

            Section {
                Button("Invite…") { show(.invite) }
                    .disabled(store.response?.ready != true || store.response?.canInvite != true || store.busy || isDemo)
                Button("Paste Invitation Link…") { show(.paste) }
                    .disabled(isDemo)
            } footer: {
                if isDemo {
                    Text("These are sample contacts. Pair with a server to make changes.")
                        .foregroundStyle(Color.textSecondary)
                } else if store.response?.canInvite == false {
                    Text("This server has no mailbox, so it cannot make invitations. You can still accept an invitation.")
                        .foregroundStyle(Color.textSecondary)
                }
            }
            .listRowBackground(Color.elevated)
        }
        .settingsForm()
    }

    private func sheet(_ route: ContactSheetRoute) -> some View {
        ContactSheet(route: route, store: store, instances: instanceNames, isDemo: isDemo, show: show)
            .id(route)
            .interactiveDismissDisabled(store.busy)
    }

    private func show(_ route: ContactSheetRoute?) {
        store.actionError = nil
        self.route = route
        if route == nil { close?() }
    }
}

struct ContactSetupRows: View {
    let store: ContactsStore

    var body: some View {
        if store.response?.settingUp == true {
            ProgressView("Setting up Contacts…")
        } else {
            Text("Contacts needs an encryption library on the server. Installing it takes a few seconds.")
                .foregroundStyle(Color.textSecondary)
            Button("Set Up") { Task { await store.apply { try await $0.setupContacts() } } }
                .disabled(store.busy)
        }
        if let problem = store.response?.problem {
            Text(problem).foregroundStyle(Color.warning)
        }
    }
}

extension ContactState {
    var label: LocalizedStringKey {
        switch self {
        case .invited: "Invitation Created"
        case .joining: "Waiting for a Reply"
        case .compare: "Compare Codes"
        case .waiting: "Waiting for the Other Person"
        case .active: "Connected"
        case .blocked: "Blocked"
        case .ended: "Ended"
        case .unknown: "Unknown State"
        }
    }
}

/// A deep link waits here until the app has a paired server. All writes still start from the sheet's buttons.
struct ContactInvitationPresenter: ViewModifier {
    let session: SHAFTSession?
    @Binding var pending: ContactInvitationLink?
    var enabled = true

    func body(content: Content) -> some View {
        content.sheet(isPresented: Binding(get: {
            enabled && pending != nil && session?.isPaired == true && session?.isDemo == false
        }, set: { presented in
            if enabled, !presented, session?.isPaired == true, session?.isDemo == false { pending = nil }
        })) {
            if let pending, let instances = session?.store {
                ContactsSettingsPane(instances: instances, isDemo: false, initialRoute: .accept(pending)) {
                    self.pending = nil
                }
                .id(pending)
                .id(ObjectIdentifier(instances))
            }
        }
    }
}

#if DEBUG
@MainActor
@Observable
final class ContactsDevRequest {
    private(set) var route: ContactSheetRoute?
    private(set) var revision = 0

    func show(_ route: ContactSheetRoute?) {
        self.route = route
        revision += 1
    }
}

extension EnvironmentValues {
    @Entry var contactsDevRequest: ContactsDevRequest?
}
#endif
