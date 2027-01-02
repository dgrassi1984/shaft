import SHAFTKit
import SwiftUI

/// Folder… from the composer's + menu where the server Mac's folders cannot be browsed from here (iOS, or a Mac paired
/// with another Mac): a folder already shared is one tap from the message, and any other folder on the server Mac is
/// shared read-only by its path. Either way the draft names it as `shared/<label>/`.
struct ShareFolderSheet: View {
    let chat: ChatStore
    let instance: String
    @Environment(\.dismiss) private var dismiss
    @State private var folders: [AccessResponse.SharedFolder]?
    @State private var read = ReadState()
    @State private var path = ""
    @State private var sharing = false
    @State private var shareError: String?

    private var trimmedPath: String { path.trimmingCharacters(in: .whitespacesAndNewlines) }

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    LoadWarnings(read.failure) { await load() }
                    let hasRows = folders?.isEmpty == false
                    if read.isEmpty(hasRows: hasRows) {
                        Text("No shared folders yet.").foregroundStyle(Color.textSecondary)
                    } else if read.isPending(hasRows: hasRows) {
                        LoadPending("Loading shared folders…")
                    }
                    if let folders {
                        ForEach(folders, id: \.label) { folder in
                            Button { mention(folder) } label: {
                                VStack(alignment: .leading, spacing: Design.Space.s4) {
                                    Text("shared/\(folder.label)/")
                                    Text(folder.path).font(.caption).foregroundStyle(Color.textSecondary)
                                    if folder.write == true {
                                        Text("Read and write").font(.caption).foregroundStyle(Color.textSecondary)
                                    }
                                }
                                .multilineTextAlignment(.leading)
                                .frame(maxWidth: .infinity, alignment: .leading)
                            }
                            .buttonStyle(.borderless)
                        }
                    }
                } header: {
                    Text("Shared with \(instance)")
                }
                Section {
                    HStack {
                        TextField("Folder path on the server Mac", text: $path)
                            .autocorrectionDisabled()
                            #if os(iOS)
                            .textInputAutocapitalization(.never)
                            #endif
                            .onSubmit { if !trimmedPath.isEmpty { share(trimmedPath) } }
                        Button("Share") { share(trimmedPath) }
                            .buttonStyle(.borderless)
                            .disabled(trimmedPath.isEmpty)
                    }
                    if let shareError {
                        Text(shareError).foregroundStyle(Color.warning)
                    }
                } header: {
                    Text("Another folder")
                } footer: {
                    Text("New folders are shared read-only from \(instance)'s reply to this message on. You can allow changes or stop sharing in Settings → Access.")
                        .foregroundStyle(Color.textSecondary)
                }
            }
            .disabled(sharing)
            .navigationTitle("Add a Folder")
            #if os(iOS)
            .navigationBarTitleDisplayMode(.inline)
            #endif
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() }.disabled(sharing) }
                if sharing { ToolbarItem(placement: .confirmationAction) { ProgressView().controlSize(.small) } }
            }
            // Once sent, a grant is not called back by closing the sheet: it stays until its answer is in.
            .interactiveDismissDisabled(sharing)
            .task { await load() }
        }
        .sheetFrame(minWidth: 460, minHeight: 360)
        .staysThroughQuit()
    }

    private func load() async {
        do {
            let answer = try await chat.sharedFolders() ?? []
            guard !Task.isCancelled else { return }
            folders = answer
            read.succeed()
        } catch {
            if !Task.isCancelled { read.fail(error) }
        }
    }

    private func share(_ folder: String) {
        guard !folder.isEmpty else { return }
        run { await chat.shareFolders([folder]) }
    }

    private func mention(_ folder: AccessResponse.SharedFolder) {
        run { await chat.mentionSharedFolder(folder) }
    }

    private func run(_ action: @escaping @MainActor () async -> Bool) {
        guard !sharing else { return }
        UXLog.shared.record(.compose, "attach", ["kind": .word("folder")])
        sharing = true
        shareError = nil
        Task {
            defer { sharing = false }
            if await action() {
                dismiss()
            } else {
                shareError = chat.actionError?.message ?? String(localized: "Could not add the folder.")
                await load()
            }
        }
    }
}
