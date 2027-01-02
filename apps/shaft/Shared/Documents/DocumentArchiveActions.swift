import SHAFTKit
import SwiftUI

struct DocumentArchiveButton: View {
    let path: String
    let docs: DocumentsStore
    @Binding var selection: ArchiveSelection?
    @Binding var problem: String?
    @Environment(InstancesStore.self) private var instances

    var body: some View {
        if let archive = docs.list?.archive {
            if let id = archive.docs[path] {
                Button { selection = ArchiveSelection(id: id) } label: {
                    Text("Show in Archive", tableName: "DocumentArchive")
                }
            } else {
                Button { add() } label: { Text("Add to Archive", tableName: "DocumentArchive") }
            }
        }
    }

    private func add() {
        Task {
            do {
                let added = try await instances.client.addToArchive(docs.instance, path: path)
                await docs.refresh()
                selection = ArchiveSelection(id: added.id)
            } catch {
                problem = APIError.from(error)?.message
            }
        }
    }
}

struct ArchiveSelection: Identifiable {
    let id: String
}

extension View {
    func archiveDocumentSheet(selection: Binding<ArchiveSelection?>, problem: Binding<String?>,
                              docs: DocumentsStore, client: APIClient, open: @escaping (String) -> Void) -> some View {
        modifier(ArchiveDocumentSheet(selection: selection, problem: problem, docs: docs, client: client, open: open))
    }
}

private struct ArchiveDocumentSheet: ViewModifier {
    @Binding var selection: ArchiveSelection?
    @Binding var problem: String?
    let docs: DocumentsStore
    let client: APIClient
    let open: (String) -> Void
    @State private var documentToOpen: String?

    func body(content: Content) -> some View {
        content
            .sheet(item: $selection, onDismiss: {
                if let path = documentToOpen {
                    documentToOpen = nil
                    open(path)
                }
            }) { selected in
                let showLive: (SidebarPin) -> Void = { pin in
                    documentToOpen = pin.path
                    selection = nil
                }
                let refresh: @MainActor () async -> Void = { await docs.refresh() }
                NavigationStack {
                    ArchivedDocumentView(id: selected.id, client: client, open: showLive, changed: refresh)
                        .toolbar {
                            ToolbarItem(placement: .cancellationAction) { Button("Done") { selection = nil } }
                        }
                        .archiveDestinations(client: client, open: showLive, changed: refresh,
                                             closeArchive: { selection = nil })
                }
                .sheetFrame(minWidth: 620, minHeight: 640)
                .staysThroughQuit()
            }
            .alert(Text("Document Archive", tableName: "DocumentArchive"), isPresented: Binding(
                get: { problem != nil }, set: { if !$0 { problem = nil } }
            )) {
                Button("OK", role: .cancel) {}
            } message: { Text(problem ?? "") }
    }
}
