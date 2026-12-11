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

struct ContactsScreen: View {
    let instances: InstancesStore
    let isDemo: Bool
    @Environment(ContactsStore.self) private var store
    @State private var selected: String?

    private var contacts: [Contact] {
        (store.response?.contacts ?? []).sorted {
            if $0.lastAt != $1.lastAt { return ($0.lastAt ?? .distantPast) > ($1.lastAt ?? .distantPast) }
            return $0.name.localizedStandardCompare($1.name) == .orderedAscending
        }
    }

    var body: some View {
        Group {
            if let error = store.loadError, contacts.isEmpty {
                MarkMessage("Contacts Unavailable", message: Text(verbatim: error)) {
                    Button("Try Again") { Task { await store.refresh() } }.buttonStyle(ProminentAction())
                }
            } else if store.response == nil {
                ProgressView("Loading Contacts…").frame(maxWidth: .infinity, maxHeight: .infinity)
            } else if contacts.isEmpty {
                MarkMessage("No Contacts", message: Text("Add a contact in Settings."))
            } else {
                List {
                    ForEach(contacts) { contact in
                        Button {
                            selected = contact.id
                        } label: {
                            VStack(alignment: .leading, spacing: Design.Space.s4) {
                                Text(verbatim: contact.name).font(.headline)
                                ContactTopicsSubtitle(contact: contact)
                                Text(verbatim: contact.instance).foregroundStyle(Color.textSecondary)
                                if let at = contact.lastAt {
                                    Text(at, format: .dateTime.month().day().hour().minute())
                                        .foregroundStyle(Color.textSecondary)
                                } else {
                                    Text(contact.state.label).foregroundStyle(Color.textSecondary)
                                }
                                if let waiting = contact.waiting, waiting > 0 {
                                    Text("\(waiting) waiting").foregroundStyle(Color.warning)
                                }
                            }
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .contentShape(Rectangle())
                            .accessibilityElement(children: .combine)
                        }
                        .buttonStyle(.plain)
                        .listRowBackground(Color.elevated)
                    }
                }
                .listStyle(.plain)
                .refreshable { await store.refresh() }
            }
        }
        .background(Color.canvas)
        .navigationTitle("Contacts")
        .navigationDestination(item: $selected) { id in
            if let contact = store.response?.contacts.first(where: { $0.id == id }) {
                ContactConversation(contact: contact, instances: instances, isDemo: isDemo)
                    .environment(store)
                    .id(id)
            } else {
                MarkMessage("Contact Unavailable", message: Text("This contact is no longer in the list."))
            }
        }
        .task { await store.refresh() }
    }
}
