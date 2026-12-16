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
    @FocusState private var composing: Bool
    @State private var store: ContactConversationStore
    @State private var showingDetails = false
    @State private var text = ""
    @State private var replyTo: String?
    @State private var sendKeys: [SendIdentity: String] = [:]
    @State private var acting = false
    @State private var actionError: String?
    @State private var review: Review?
    @State private var dictation = FieldDictation()

    init(contact: Contact, instances: InstancesStore, isDemo: Bool) {
        self.contact = contact
        self.instances = instances
        self.isDemo = isDemo
        _store = State(initialValue: ContactConversationStore(client: instances.client, id: contact.id))
    }

    private struct SendIdentity: Hashable {
        let bytes: Data
        let replyTo: String?
    }

    private enum Review: Identifiable {
        case address(URL)
        case cleaned(String, replyTo: String?)
        case draft(String, replyTo: String?)

        var id: String {
            switch self {
            case .address: "address"
            case .cleaned: "cleaned"
            case .draft: "draft"
            }
        }

        var title: LocalizedStringKey {
            switch self {
            case .address: "Open Address?"
            case .cleaned: "Review Cleaned Text"
            case .draft: "Replace Composer Text?"
            }
        }
    }

    private var current: Contact { store.answer?.contact ?? contact }
    private var canSend: Bool { current.state == .active && contacts.response?.stopped != true }
    private var polling: Bool { scenePhase != .background && !showingDetails }
    private var canAct: Bool { !acting && !isDemo }
    private var validText: Bool {
        !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty && text.unicodeScalars.count <= 4000
    }

    var body: some View {
        transcript
            .safeAreaInset(edge: .bottom, spacing: 0) { composer }
            .background(Color.canvas)
            .navigationTitle(Text(verbatim: current.name))
            .toolbar {
                ToolbarItem(placement: .primaryAction) {
                    Button { showingDetails = true } label: { Label("Contact Details", systemImage: "info.circle") }
                }
            }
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
            .sheet(item: $review) { item in reviewSheet(item) }
            .onChange(of: actionError) { _, error in
                if let error { Announce.say(error) }
            }
            .task { await store.refresh() }
            .task(id: polling) {
                guard polling else { return }
                while !Task.isCancelled {
                    do { try await Task.sleep(for: .seconds(5)) } catch { return }
                    await store.refresh()
                    await updateContactList()
                }
            }
    }

    private var transcript: some View {
        let messages = store.messages
        let incoming = Set(messages.filter { $0.from == .them }.map(\.id))
        let replies = Dictionary(grouping: messages.filter { $0.waitingReplyParent != nil },
                                 by: \.waitingReplyParent)
        return ScrollView {
            LazyVStack(alignment: .leading, spacing: Design.Space.s16) {
                if let error = store.loadError {
                    Text(verbatim: error).foregroundStyle(Color.warning)
                    Button("Try Again") { Task { await store.refresh() } }
                }
                if store.answer == nil && store.loadError == nil {
                    ProgressView("Loading Conversation…")
                }
                if store.answer != nil, messages.isEmpty {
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
        .refreshable { await store.refresh() }
    }

    /// A reply waiting for approval is outlined and grouped under the message it answers.
    private func messageRow(_ message: ContactMessage) -> some View {
        let waiting = message.isWaitingForApproval
        let mine = message.from == .operator || ((message.from == .instance || message.from == .reader) && !waiting)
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
                        Button { review = .address(url) } label: {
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
                } else if waiting, let body = message.text {
                    draftActions(message, text: body)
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
        case .instance: parts.append(Text(verbatim: current.instance).fontWeight(.semibold))
        case .reader:
            parts.append(Text("Automatic reply (old)").fontWeight(.semibold))
            if let topic = message.topic { parts.append(Text(verbatim: topic)) }
        case .operator: parts.append(Text("You").fontWeight(.semibold))
        case .unknown: parts.append(Text("Unknown sender").fontWeight(.semibold))
        }
        if let state = message.state.deliveryLabel(instance: current.instance) {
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
        if message.state == .held {
            ViewThatFits(in: .horizontal) {
                HStack(spacing: Design.Space.s8) { heldButtons(message) }
                VStack(alignment: .leading, spacing: Design.Space.s8) { heldButtons(message) }
            }
        } else if message.state == .unreadable {
            Button("Nothing to Do") { act(message, .dismiss) }.disabled(!canAct)
        }
        if message.passed && message.state != .delivered {
            Text("Passed to Instance").font(.footnote).foregroundStyle(Color.textSecondary)
        }
    }

    @ViewBuilder
    private func heldButtons(_ message: ContactMessage) -> some View {
        Button("Write a Reply") { beginReply(to: message.id) }.disabled(!canSend || !canAct)
        Button("Nothing to Do") { act(message, .dismiss) }.disabled(!canAct)
    }

    private func draftActions(_ draft: ContactMessage, text: String) -> some View {
        ViewThatFits(in: .horizontal) {
            HStack(spacing: Design.Space.s12) { draftButtons(draft, text: text) }
            VStack(alignment: .leading, spacing: Design.Space.s8) { draftButtons(draft, text: text) }
        }
    }

    @ViewBuilder
    private func draftButtons(_ draft: ContactMessage, text: String) -> some View {
        Button("Send") {
            Task {
                await run(replyingTo: draft.replyTo) {
                    try await $0.approveContactDraft(contact.id, message: draft.id, text: text)
                }
            }
        }
        .buttonStyle(ProminentAction())
        .disabled(!canSend || !canAct)
        .accessibilityLabel("Send Draft")
        Button("Edit") {
            if self.text.isEmpty {
                beginReply(to: draft.replyTo, using: text)
            } else {
                review = .draft(text, replyTo: draft.replyTo)
            }
        }
            .disabled(!canSend || !canAct)
            .accessibilityLabel("Edit Draft")
        Button("Discard", role: .destructive) { act(draft, .reject) }.disabled(!canAct)
            .accessibilityLabel("Discard Draft")
    }

    private var composer: some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            if let actionError {
                Text(verbatim: actionError)
                    .foregroundStyle(Color.warning)
                    .textSelection(.enabled)
            }
            if isDemo {
                Text("This is a sample conversation.").foregroundStyle(Color.textSecondary)
            } else if store.answer != nil {
                if canSend {
                    if let replyTo {
                        HStack(alignment: .top) {
                            VStack(alignment: .leading) {
                                Text("Reply to \(current.name)").font(.subheadline.weight(.semibold))
                                if let original = store.messages.first(where: { $0.id == replyTo })?.text {
                                    Text(verbatim: original).lineLimit(2).foregroundStyle(Color.textSecondary)
                                }
                            }
                            Spacer(minLength: Design.Space.s8)
                            Button("Cancel Reply", systemImage: "xmark.circle") { self.replyTo = nil }
                                .labelStyle(.iconOnly)
                                .disabled(acting)
                        }
                    }
                    HStack(alignment: .bottom, spacing: Design.Space.s8) {
                        TextField("Message to \(current.name)", text: $text, axis: .vertical)
                            .lineLimit(1...6)
                            .textFieldStyle(.plain)
                            .focused($composing)
                            .padding(.horizontal, Design.Space.s12)
                            .padding(.vertical, Design.Space.s8)
                            .background(Color.canvas, in: RoundedRectangle(cornerRadius: Design.Radius.chip, style: .continuous))
                            .overlay {
                                RoundedRectangle(cornerRadius: Design.Radius.chip, style: .continuous)
                                    .strokeBorder(Color.hairline, lineWidth: 1)
                            }
                        DictateButton(dictation, text: $text, instance: current.instance)
                        Button { send() } label: {
                            Label("Send Message", systemImage: "arrow.up.circle.fill")
                                .labelStyle(.iconOnly)
                                .font(.system(size: 28))
                                .foregroundStyle(validText && !acting ? Color.brand : Color.textTertiary)
                        }
                        .buttonStyle(.plain)
                        .keyboardShortcut(.return, modifiers: .command)
                        .disabled(!validText || acting)
                    }
                    .disabled(acting)
                    if text.unicodeScalars.count > 4000 {
                        Text("Use 4,000 characters or fewer.").font(.footnote).foregroundStyle(Color.warning)
                    }
                } else {
                    Text(contacts.response?.stopped == true
                         ? "Contacts is on hold. Resume it in Settings."
                         : "This contact cannot receive messages right now.")
                        .foregroundStyle(Color.textSecondary)
                }
            }
        }
        .frame(maxWidth: 680, alignment: .leading)
        .padding(Design.Space.s12)
        .frame(maxWidth: .infinity)
        .background(Color.elevated)
    }

    private func reviewSheet(_ item: Review) -> some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: Design.Space.s12) {
                    switch item {
                    case .address(let url):
                        Text("Open this address in your browser?")
                        Text(verbatim: url.absoluteString).textSelection(.enabled)
                    case .draft(let draft, _):
                        Text("Editing this draft replaces the message in the composer.")
                        Text(verbatim: draft).textSelection(.enabled)
                    case .cleaned(let cleaned, _):
                        Text("A credential was removed. Review this text before using it in your message.")
                        Text(verbatim: cleaned).textSelection(.enabled)
                        if !text.isEmpty {
                            Text("Using this text replaces the message in the composer.").foregroundStyle(Color.textSecondary)
                        }
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(Design.Space.s16)
            }
            .navigationTitle(item.title)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { review = nil } }
                ToolbarItem(placement: .confirmationAction) {
                    switch item {
                    case .address(let url):
                        Button("Open Address") {
                            review = nil
                            openURL(url)
                        }
                    case .draft(let draft, let target):
                        Button("Edit Draft") {
                            review = nil
                            beginReply(to: target, using: draft)
                        }
                    case .cleaned(let cleaned, let target):
                        Button("Use Cleaned Text") {
                            review = nil
                            beginReply(to: target, using: cleaned)
                        }
                    }
                }
            }
        }
        .sheetFrame(minWidth: 360, minHeight: 220)
    }

    private func beginReply(to target: String?, using replacement: String? = nil) {
        replyTo = target
        if let replacement { text = replacement }
        composing = true
    }

    private func send() {
        dictation.stopNow()                                      // what is sent is what the field shows
        let body = text
        let target = replyTo
        let identity = SendIdentity(bytes: Data(body.utf8), replyTo: target)
        let key = sendKeys[identity] ?? UUID().uuidString
        sendKeys[identity] = key
        Task {
            if await run(replyingTo: target, action: {
                try await $0.sendContactMessage(contact.id, text: body, replyTo: target, key: key)
            }) {
                sendKeys.removeAll()
                text = ""
                replyTo = nil
            }
        }
    }

    private func act(_ message: ContactMessage, _ action: ContactMessage.Action) {
        Task { await run { try await $0.actOnContactMessage(contact.id, message: message.id, action: action) } }
    }

    @discardableResult
    private func run(replyingTo target: String? = nil,
                     action: (APIClient) async throws -> ContactMessagesResponse) async -> Bool {
        guard canAct else { return false }
        acting = true
        defer { acting = false }
        actionError = nil
        do {
            try await store.apply(action)
        } catch {
            guard let error = APIError.from(error) else { return false }
            actionError = error.message
            if error.code == "changed" {
                let reloaded = await store.refresh(force: true)
                let message = reloaded
                    ? String(localized: "The conversation was reloaded. Review it before sending again.")
                    : String(localized: "The conversation could not be reloaded. Try refreshing it before sending again.")
                actionError = "\(error.message) \(message)"
            } else if let cleaned = error.cleaned {
                review = .cleaned(cleaned, replyTo: target)
            }
            return false
        }
        Task {
            if store.hasLoadedEarlier { await store.refresh(force: true) }
            await updateContactList()
        }
        return true
    }

    private func updateContactList() async {
        guard let latest = store.answer?.contact,
              let listed = contacts.response?.contacts.first(where: { $0.id == latest.id }),
              latest.waiting != listed.waiting || latest.lastAt != listed.lastAt else { return }
        await contacts.refresh()
    }
}

private extension ContactMessage.State {
    func deliveryLabel(instance: String) -> LocalizedStringKey? {
        switch self {
        case .delivered: "Given to \(instance)"
        case .checking: "Checking…"
        case .waiting: "Waiting for Approval"
        case .sending: "Sending"
        case .sent: "In Mailbox"
        case .received: "Received"
        case .unconfirmed: "Not Confirmed"
        case .rejected, .failed: "Not Sent"
        case .unknown: "Unknown State"
        case .new, .drafted, .held, .answered, .dismissed, .unreadable: nil
        }
    }
}
