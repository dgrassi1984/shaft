import Foundation
import SHAFTKit
import SwiftUI

struct ContactConversation: View {
    let contact: Contact
    let instances: InstancesStore
    let isDemo: Bool
    @Environment(ContactsStore.self) private var contacts
    @Environment(\.openURL) private var openURL
    @Environment(\.scenePhase) private var scenePhase
    @Environment(\.pageChrome) private var pageChrome
    #if os(macOS)
    @Environment(\.windowTitle) private var windowTitle
    @State private var hasStartedPolling = false
    #endif
    @State private var store: ContactConversationStore
    @State private var showingDetails = false
    @State private var acting = false
    @State private var actionError: String?
    @State private var address: URL?

    init(contact: Contact, instances: InstancesStore, isDemo: Bool) {
        self.contact = contact
        self.instances = instances
        self.isDemo = isDemo
        _store = State(initialValue: ContactConversationStore(client: instances.client, id: contact.id))
    }

    private var current: Contact { store.answer?.contact ?? contact }
    private var canApprove: Bool { current.state == .active && contacts.response?.stopped != true }
    private var polling: Bool { scenePhase != .background && pageChrome != .hidden && !showingDetails }
    private var canAct: Bool { !acting && !isDemo }
    var body: some View {
        transcript
            .safeAreaInset(edge: .bottom, spacing: 0) { footer }
            .uxScreen("contact.conversation")
            .background(Color.canvas)
            #if os(macOS)
            .navigationTitle(Text(verbatim: windowTitle ?? current.conversationTitle))
            .pageActions(title: current.conversationTitle) { detailsButton }
            #else
            .navigationTitle(Text(verbatim: current.conversationTitle))
            .toolbar {
                ToolbarItem(placement: .primaryAction) { detailsButton }
            }
            #endif
            .sheet(isPresented: $showingDetails, onDismiss: {
                Task {
                    await contacts.refresh()
                    await store.refresh()
                }
            }) {
                ContactsSettingsPane(instances: instances, isDemo: isDemo, initialRoute: .contact(contact.id)) {
                    showingDetails = false
                }
            }
            .sheet(isPresented: Binding(get: { address != nil }, set: { if !$0 { address = nil } })) {
                if let address { addressSheet(address) }
            }
            .onChange(of: actionError) { _, error in
                if let error { Announce.say(error) }
            }
            .task { await store.refresh() }
            .task(id: polling) {
                guard polling else { return }
                #if os(macOS)
                // The first load is separate; catch up at once when polling resumes.
                if hasStartedPolling {
                    await store.refresh()
                    if !Task.isCancelled { await updateContactList() }
                }
                hasStartedPolling = true
                #endif
                while !Task.isCancelled {
                    do { try await Task.sleep(for: .seconds(5)) } catch { return }
                    await store.refresh()
                    if !Task.isCancelled { await updateContactList() }
                }
            }
    }

    private var detailsButton: some View {
        Button { showingDetails = true } label: { Label("Contact Details", systemImage: "info.circle") }
    }

    private var transcript: some View {
        let messages = store.messages
        let incoming = Set(messages.filter { $0.from == .them }.map(\.id))
        let replies = Dictionary(grouping: messages.filter { $0.waitingReplyParent != nil },
                                 by: \.waitingReplyParent)
        return ScrollView {
            LazyVStack(alignment: .leading, spacing: Design.Space.s16) {
                LoadWarnings(store.messagesRead.failure) { await store.retry() }
                    .disabled(store.refreshing || store.busy)
                if store.messagesRead.isPending(hasRows: !messages.isEmpty) {
                    LoadPending("Loading Conversation…")
                } else if store.messagesRead.isUpdating(hasRows: !messages.isEmpty) {
                    LoadUpdating()
                } else if store.messagesRead.isEmpty(hasRows: !messages.isEmpty) {
                    Text("No messages yet.").foregroundStyle(Color.textSecondary)
                        .frame(maxWidth: .infinity)
                }
                if store.hasEarlier {
                    Button("Load Earlier Messages") { Task { await store.refresh(earlier: true) } }
                        .disabled(store.refreshing || store.busy)
                }
                ForEach(messages) { message in
                    if message.from == .them {
                        VStack(alignment: .leading, spacing: Design.Space.s8) {
                            messageRow(message)
                            ForEach(replies[message.id] ?? []) { draft in
                                messageRow(draft).padding(.leading, Design.Space.s16)
                            }
                        }
                    } else if message.waitingReplyParent.map(incoming.contains) != true {
                        messageRow(message)
                    }
                }
            }
            .frame(maxWidth: 680, alignment: .leading)
            .padding(Design.Space.s16)
            .frame(maxWidth: .infinity)
        }
        .defaultScrollAnchor(.bottom, for: .initialOffset)
        .id(store.answer != nil)
        .refreshable {
            UXLog.shared.record(.control, "refresh", at: UXPlace(file: #fileID, line: #line, function: #function))
            await store.refresh()
        }
    }

    /// A reply waiting for approval is outlined and grouped under the message it answers.
    private func messageRow(_ message: ContactMessage) -> some View {
        let waiting = message.isWaitingForApproval
        let mine = message.from == .operator || message.from == .instance || message.from == .reader
        let shape = RoundedRectangle(cornerRadius: Design.Radius.bubble, style: .continuous)
        return HStack(spacing: 0) {
            if mine { Spacer(minLength: Design.Space.s24 * 2) }
            VStack(alignment: .leading, spacing: Design.Space.s8) {
                header(message)
                if let body = message.text {
                    Text(verbatim: body)
                        .textSelection(.enabled)
                        .contextMenu { Button("Copy Message") { Clipboard.copy(body) } }
                    ForEach(TextLinks.urls(in: body), id: \.self) { url in
                        Button { address = url } label: {
                            Text(verbatim: url.absoluteString).multilineTextAlignment(.leading)
                        }
                        .buttonStyle(.plain)
                        .foregroundStyle(Color.brand)
                        .accessibilityHint("Asks before opening the address")
                    }
                } else {
                    Text("This message could not be read.").foregroundStyle(Color.textSecondary)
                }
                if let why = message.why {
                    Text(verbatim: why).font(.callout).foregroundStyle(Color.textSecondary)
                }
                if message.from == .them {
                    incomingActions(message)
                } else if waiting {
                    draftActions(message)
                }
            }
            .padding(Design.Space.s12)
            .background(mine ? Color.brand.opacity(0.14) : Color.elevated, in: shape)
            .overlay {
                if waiting { shape.strokeBorder(Color.brand.opacity(0.5), style: StrokeStyle(lineWidth: 1, dash: [4, 3])) }
            }
            .frame(maxWidth: 560, alignment: mine ? .trailing : .leading)
            if !mine { Spacer(minLength: Design.Space.s24 * 2) }
        }
        .frame(maxWidth: .infinity)
    }

    private func header(_ message: ContactMessage) -> some View {
        var parts: [Text] = []
        switch message.from {
        case .them: parts.append(Text(verbatim: current.name).fontWeight(.semibold).foregroundStyle(Color.textPrimary))
        case .instance: parts.append(Text(verbatim: current.displayInstance).fontWeight(.semibold))
        case .reader:
            parts.append(Text("Automatic reply (old)").fontWeight(.semibold))
            if let topic = message.topic { parts.append(Text(verbatim: topic)) }
        case .operator: parts.append(Text("You").fontWeight(.semibold))
        case .unknown: break
        }
        if let state = message.state.deliveryLabel {
            parts.append(Text(state).foregroundStyle(message.state == .failed || message.state == .rejected
                                                     ? Color.warning : Color.textSecondary))
        }
        parts.append(Text(message.at, format: .dateTime.month().day().hour().minute()))
        let line = parts.dropFirst().reduce(parts[0]) { $0 + Text(verbatim: "  ·  ") + $1 }
        return line
            .font(.subheadline)
            .foregroundStyle(Color.textSecondary)
            .lineLimit(2)
    }

    @ViewBuilder
    private func incomingActions(_ message: ContactMessage) -> some View {
        if message.state == .held || message.state == .unreadable {
            Button("Dismiss") { act(message, .dismiss) }.disabled(!canAct)
        }
    }

    private func draftActions(_ draft: ContactMessage) -> some View {
        ViewThatFits(in: .horizontal) {
            HStack(spacing: Design.Space.s12) { draftButtons(draft) }
            VStack(alignment: .leading, spacing: Design.Space.s8) { draftButtons(draft) }
        }
    }

    @ViewBuilder
    private func draftButtons(_ draft: ContactMessage) -> some View {
        if let text = draft.text {
            Button("Send") {
                Task {
                    await run { try await $0.approveContactDraft(contact.id, message: draft.id, text: text) }
                }
            }
            .buttonStyle(ProminentAction())
            .disabled(!canApprove || !canAct)
        }
        Button("Don't Send", role: .destructive) { act(draft, .reject) }.disabled(!canAct)
    }

    private var footer: some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            if let actionError {
                Text(verbatim: actionError)
                    .foregroundStyle(Color.warning)
                    .textSelection(.enabled)
            }
            Text("Your instances talk here. To ask something, ask \(current.displayInstance) in its chat.")
                .foregroundStyle(Color.textSecondary)
        }
        .frame(maxWidth: 680, alignment: .leading)
        .padding(Design.Space.s12)
        .frame(maxWidth: .infinity)
        .background(Color.elevated)
    }

    private func addressSheet(_ url: URL) -> some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: Design.Space.s12) {
                    Text("Open this address in your browser?")
                    Text(verbatim: url.absoluteString).textSelection(.enabled)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(Design.Space.s16)
            }
            .uxScreen("contact.address")
            .navigationTitle("Open Address?")
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { address = nil } }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Open Address") {
                        address = nil
                        openURL(url)
                    }
                }
            }
        }
        .sheetFrame(minWidth: 360, minHeight: 220)
    }

    private func act(_ message: ContactMessage, _ action: ContactMessage.Action) {
        Task { await run { try await $0.actOnContactMessage(contact.id, message: message.id, action: action) } }
    }

    private func run(_ action: (APIClient) async throws -> ContactMessagesResponse) async {
        guard canAct else { return }
        acting = true
        defer { acting = false }
        actionError = nil
        do {
            try await store.apply(action)
        } catch {
            guard let error = APIError.from(error) else { return }
            actionError = error.message
            if error.code == "changed" {
                let reloaded = await store.refresh(force: true)
                let message = reloaded
                    ? String(localized: "The conversation was reloaded. Review it before sending again.")
                    : String(localized: "The conversation could not be reloaded. Try refreshing it before sending again.")
                actionError = "\(error.message) \(message)"
            }
            return
        }
        Task {
            if store.hasLoadedEarlier { await store.refresh(force: true) }
            await updateContactList()
        }
    }

    private func updateContactList() async {
        guard let latest = store.answer?.contact,
              let listed = contacts.response?.contacts.first(where: { $0.id == latest.id }),
              latest.waiting != listed.waiting || latest.lastAt != listed.lastAt else { return }
        await contacts.refresh()
    }
}

private extension ContactMessage.State {
    var deliveryLabel: LocalizedStringKey? {
        switch self {
        case .checking: "Checking…"
        case .waiting: "Waiting for Approval"
        case .sending: "Sending"
        case .sent: "In Mailbox"
        case .received: "Received"
        case .unconfirmed: "Not Confirmed"
        case .rejected, .failed: "Not Sent"
        case .unknown: "Unknown State"
        case .new, .drafted, .held, .answered, .dismissed, .unreadable, .delivered: nil
        }
    }
}
