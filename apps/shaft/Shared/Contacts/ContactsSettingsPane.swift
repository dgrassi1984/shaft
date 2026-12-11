import SHAFTKit
import SwiftUI
#if os(macOS)
import AppKit
#elseif os(iOS)
import UIKit
#endif

enum ContactSheetRoute: Hashable {
    case invite, paste, accept(ContactInvitationLink), contact(String), topic(String, String)

    var initialTopic: String? {
        if case .topic(_, let id) = self { return id }
        return nil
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
                                    ContactTopicsSubtitle(contact: contact)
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
    @State private var presentation = ContactInvitationPresentation()
    @State private var host = ContactInvitationHost()

    private var canPresent: Bool {
        enabled && session?.isPaired == true && session?.isDemo == false
    }

    private struct Request: Equatable {
        let link: ContactInvitationLink?
        let sheetID: ContactInvitationPresentation.Item.ID?
    }

    func body(content: Content) -> some View {
        let item = presentation.item
        let request = Request(link: canPresent ? pending : nil, sheetID: item?.id)
        content
            .background(ContactInvitationAnchor(host: host))
            .sheet(item: Binding(get: { presentation.item }, set: { value in
                if value == nil, let item { presentation.dismiss(item.id) }
            })) { item in
                if let instances = session?.store {
                    ContactInvitationContent(instances: instances, id: item.id, presentation: $presentation,
                                             pending: $pending)
                        .id(ObjectIdentifier(instances))
                }
            }
            .task(id: request) {
                guard let link = request.link else { return }
                // Only check the host while a pending invitation is waiting for another presentation to finish.
                while !Task.isCancelled, pending == link {
                    if presentation.receive(link, hostAvailable: host.available) { return }
                    do { try await Task.sleep(for: .milliseconds(100)) } catch { return }
                }
            }
    }
}

@MainActor
private final class ContactInvitationHost {
    #if os(macOS)
    weak var view: NSView?

    var available: Bool {
        guard let window = view?.window else { return false }
        return window.attachedSheet == nil
    }
    #elseif os(iOS)
    weak var view: UIView?

    var available: Bool {
        guard let root = view?.window?.rootViewController else { return false }
        return !hasPresentation(root)
    }

    private func hasPresentation(_ controller: UIViewController) -> Bool {
        if controller.presentedViewController != nil { return true }
        return controller.children.contains { hasPresentation($0) }
    }
    #endif
}

#if os(macOS)
private struct ContactInvitationAnchor: NSViewRepresentable {
    let host: ContactInvitationHost

    func makeNSView(context: Context) -> NSView {
        let view = NSView()
        host.view = view
        return view
    }

    func updateNSView(_ view: NSView, context: Context) {}
}
#elseif os(iOS)
private struct ContactInvitationAnchor: UIViewRepresentable {
    let host: ContactInvitationHost

    func makeUIView(context: Context) -> UIView {
        let view = UIView()
        view.isUserInteractionEnabled = false
        host.view = view
        return view
    }

    func updateUIView(_ view: UIView, context: Context) {}
}
#endif

private struct ContactInvitationContent: View {
    let instances: InstancesStore
    let id: ContactInvitationPresentation.Item.ID
    @Binding var presentation: ContactInvitationPresentation
    @Binding var pending: ContactInvitationLink?

    var body: some View {
        if let item = presentation.item, item.id == id {
            ContactsSettingsPane(instances: instances, isDemo: false, initialRoute: .accept(item.link)) {
                presentation.dismiss(id, link: item.link)
            }
            .id(item.link)
            .onAppear {
                if pending == item.link { pending = nil }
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
