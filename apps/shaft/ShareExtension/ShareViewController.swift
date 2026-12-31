import Observation
import SHAFTKit
import SwiftUI
#if os(macOS)
import AppKit
typealias ShareController = NSViewController
#else
import UIKit
typealias ShareController = UIViewController
#endif

/// A share card over the host app. Files stay in this extension's container until it finishes or is cancelled.
@MainActor
final class ShareViewController: ShareController {
    private let model = ShareModel()

    #if os(macOS)
    override func loadView() {
        view = NSView(frame: CGRect(x: 0, y: 0, width: 420, height: 440))
    }
    #endif

    override func viewDidLoad() {
        super.viewDidLoad()
        PhotoCodes.warmUp()
        let card = ShareCard(model: model, cancel: { [weak self] in
            self?.model.cancel()
            self?.extensionContext?.cancelRequest(withError: NSError(domain: NSCocoaErrorDomain,
                                                                      code: NSUserCancelledError))
        }, complete: { [weak self] in
            self?.model.cleanUp()
            self?.extensionContext?.completeRequest(returningItems: nil)
        })
        #if os(macOS)
        let host = NSHostingController(rootView: card)
        #else
        let host = UIHostingController(rootView: card)
        #endif
        addChild(host)
        host.view.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(host.view)
        NSLayoutConstraint.activate([
            host.view.leadingAnchor.constraint(equalTo: view.leadingAnchor),
            host.view.trailingAnchor.constraint(equalTo: view.trailingAnchor),
            host.view.topAnchor.constraint(equalTo: view.topAnchor),
            host.view.bottomAnchor.constraint(equalTo: view.bottomAnchor),
        ])
        #if os(iOS)
        host.didMove(toParent: self)
        #endif
        preferredContentSize = CGSize(width: 420, height: 440)
        let items = extensionContext?.inputItems as? [NSExtensionItem] ?? []
        model.start(items)
    }
}

@MainActor
@Observable
private final class ShareModel {
    var instances: [InstanceRow] = []
    var selected = ""
    var note = ""
    var items: [SharedItem] = []
    var loading = true
    var sending = false
    var sent = false
    var error: String?
    private var client: APIClient?
    private var task: Task<Void, Never>?
    private var pending: (instance: String, message: OutgoingMessage)?
    private let directory = FileManager.default.temporaryDirectory.appending(path: "shaft-share-\(UUID().uuidString)")

    var content: SharedItems { SharedItems(items, note: note) }
    /// What came from the other app, without the line typed in the field above it.
    var sharedText: String { SharedItems(items).text }
    var canSend: Bool { !loading && !sending && !sent && client != nil && !selected.isEmpty && content.isSendable }
    /// Loading the pairing or the instances failed (no connection, Tailscale off): Retry loads them again, keeping the
    /// shared items already read, instead of a Send that can't be enabled.
    var needsReload: Bool { !loading && !sent && error != nil && (client == nil || instances.isEmpty) }
    var locked: Bool { pending != nil || sending || sent }

    func start(_ input: [NSExtensionItem]) {
        task = Task {
            defer { loading = false }
            do {
                // Read the shared items before the network, so a Retry of the instances below keeps the same files.
                try Task.checkCancellation()
                let count = input.flatMap { $0.attachments ?? [] }.filter { ShareItemLoader.isFile($0) }.count
                if let message = SharedItems.fileCountMessage(count) {
                    items = [.refused(message)]
                    return
                }
                try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
                var index = 0
                for inputItem in input {
                    if let text = inputItem.attributedContentText?.string, !text.isEmpty { items.append(.text(text)) }
                    for provider in inputItem.attachments ?? [] {
                        try Task.checkCancellation()
                        items.append(await ShareItemLoader.load(provider, index: index, directory: directory))
                        index += 1
                    }
                }
                try Task.checkCancellation()
            } catch {
                self.error = APIError.from(error)?.message
                if Task.isCancelled { cleanUp() }
                return
            }
            if content.refusalMessages.isEmpty { await loadInstances() }
        }
    }

    /// Retry after the pairing or the instances could not be loaded.
    func reload() {
        guard needsReload else { return }
        loading = true
        error = nil
        task = Task {
            defer { loading = false }
            await loadInstances()
        }
    }

    private func loadInstances() async {
        do {
            guard let credential = try KeychainStore.forMainBundle().load() else {
                error = "Open SHAFT and pair it first"
                return
            }
            let client = APIClient(credential: credential)
            self.client = client
            let result = try await client.instances()
            guard !Task.isCancelled else { return }
            guard case .value(let response, _) = result else {
                error = "Could not read the instances."
                return
            }
            instances = response.instances
            let previous = UserDefaults.standard.string(forKey: "lastSharedInstance")
            selected = instances.first(where: { $0.name == previous })?.name ?? instances.first?.name ?? ""
            if instances.isEmpty { error = "No instances available. Open SHAFT to create one." }
        } catch {
            guard !Task.isCancelled else { return }
            self.error = APIError.from(error).map { $0.isUnpaired ? "Open SHAFT and pair it first" : $0.message }
                ?? "Could not read the instances."
        }
    }

    func send(complete: @escaping @MainActor () -> Void) {
        guard canSend, let client else { return }
        if pending == nil {
            pending = (selected, OutgoingMessage(text: content.text, mode: .now, files: content.files))
        }
        guard let pending else { return }
        sending = true
        error = nil
        task = Task {
            defer { sending = false }
            do {
                var message = pending.message
                await message.readPhotoCodes()
                try Task.checkCancellation()
                self.pending = (pending.instance, message)
                _ = try await client.send(pending.instance, message)
                try Task.checkCancellation()
                sent = true
                try await Task.sleep(for: .milliseconds(700))
                complete()
            } catch {
                self.error = APIError.from(error)?.message
            }
        }
    }

    func cancel() {
        task?.cancel()
        cleanUp()
    }

    func cleanUp() { try? FileManager.default.removeItem(at: directory) }

    deinit { try? FileManager.default.removeItem(at: directory) }
}

@MainActor
private struct ShareCard: View {
    @Bindable var model: ShareModel
    let cancel: () -> Void
    let complete: @MainActor () -> Void

    var body: some View {
        #if os(macOS)
        VStack {
            fields
                .formStyle(.grouped)
            HStack {
                cancelButton
                    .keyboardShortcut(.cancelAction)
                Spacer()
                sendButton
                    .keyboardShortcut(.defaultAction)
            }
            .padding()
        }
        .frame(width: 420, height: 440)
        #else
        NavigationStack {
            fields
                .navigationTitle("SHAFT")
                .navigationBarTitleDisplayMode(.inline)
                .toolbar {
                    ToolbarItem(placement: .cancellationAction) { cancelButton }
                    ToolbarItem(placement: .confirmationAction) { sendButton }
                }
        }
        #endif
    }

    private var fields: some View {
        Form {
            if model.loading {
                ProgressView("Loading shared content…")
            } else if !model.content.refusalMessages.isEmpty {
                ForEach(Array(model.content.refusalMessages.enumerated()), id: \.offset) { _, message in
                    Text(message).foregroundStyle(.red)
                }
            } else if !model.instances.isEmpty {
                Picker("To:", selection: $model.selected) {
                    ForEach(model.instances) { instance in Text(instance.name).tag(instance.name) }
                }
                .disabled(model.locked)
                .onChange(of: model.selected) { _, value in
                    if !value.isEmpty { UserDefaults.standard.set(value, forKey: "lastSharedInstance") }
                }
                TextField("Add a line (optional)", text: $model.note, axis: .vertical)
                    .disabled(model.locked)
                if !model.sharedText.isEmpty { Text(model.sharedText).lineLimit(6) }
                ForEach(Array(model.content.files.enumerated()), id: \.offset) { _, file in
                    Label(file.name, systemImage: "paperclip")
                }
                ForEach(Array(model.content.unsupportedMessages.enumerated()), id: \.offset) { _, message in
                    Text(message).foregroundStyle(.red)
                }
                if !model.content.isSendable {
                    Text("Nothing to send. Share text, a URL, or a file.")
                }
            }
            if let error = model.error { Text(error).foregroundStyle(.red) }
            if model.sending { ProgressView("Sending…") }
            if model.sent { Label("Sent", systemImage: "checkmark.circle.fill") }
        }
    }

    private var cancelButton: some View { Button("Cancel", action: cancel) }

    @ViewBuilder private var sendButton: some View {
        if model.needsReload && model.content.refusalMessages.isEmpty {
            Button("Retry") { model.reload() }
        } else {
            Button(model.error == nil ? "Send" : "Retry") { model.send(complete: complete) }
                .disabled(!model.canSend)
        }
    }
}
