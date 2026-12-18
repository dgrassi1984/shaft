import SHAFTKit
import SwiftUI

enum SidePanelKind: Hashable {
    case documents, artifacts, cycles
}

/// The panel beside the chat (an inspector on a wide screen, a sheet on a phone): one bar for all of it — the
/// Documents / Artifacts / Cycles picker and ✕, there on every page — then the chosen panel. The documents', artifacts'
/// and cycles' stores live here, not in their panels, so switching segments keeps what is open, the "changed" dots
/// follow the instance while another segment shows, and Cycles comes back with what it last loaded instead of a
/// spinner (it refreshes behind what it shows).
struct SidePanel: View {
    let store: InstancesStore
    let instance: String
    let cid: String?

    var body: some View {
        SidePanelContent(store: store, instance: instance, cid: cid).id(instance)
    }
}

private struct SidePanelContent: View {
    let store: InstancesStore
    let instance: String
    let cid: String?
    @Environment(ChatScreenModel.self) private var screen
    @State private var docs: DocumentsStore
    @State private var artifacts: ArtifactsStore
    @State private var cycles: CyclesStore

    init(store: InstancesStore, instance: String, cid: String?) {
        self.store = store
        self.instance = instance
        self.cid = cid
        _docs = State(initialValue: DocumentsStore(client: store.client, instance: instance, cid: cid))
        _artifacts = State(initialValue: ArtifactsStore(client: store.client, instance: instance, cid: cid))
        _cycles = State(initialValue: CyclesStore(client: store.client, instance: instance))
    }

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: Design.Space.s8) {
                Picker("Panel", selection: Binding(get: { screen.sidePanel }, set: screen.choosePanel)) {
                    Text(documentsChanged ? "Documents •" : "Documents")
                        .accessibilityLabel(documentsChanged ? Text("Documents, changed since you looked") : Text("Documents"))
                        .tag(SidePanelKind.documents)
                    Text(artifactsChanged ? "Artifacts •" : "Artifacts")
                        .accessibilityLabel(artifactsChanged ? Text("Artifacts, changed since you looked") : Text("Artifacts"))
                        .tag(SidePanelKind.artifacts)
                    Text("Cycles").tag(SidePanelKind.cycles)
                }
                .pickerStyle(.segmented)
                .labelsHidden()     // the Mac draws a segmented picker's label beside it ("Panel")
                Button { screen.closePanel() } label: {
                    Image(systemName: "xmark")
                        .frame(width: 28, height: 28)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.borderless)
                .accessibilityLabel("Close the panel")
                #if os(macOS)
                .help("Close the panel")
                #endif
            }
            .padding(Design.Space.s12)
            switch screen.sidePanel {
            case .documents:
                DocumentsPanel(docs: docs)
                    .id("\(instance)-\(cid ?? "")")
            case .artifacts:
                ArtifactsPanel(artifacts: artifacts)
                    .id(screen.chat.ref)
            case .cycles:
                CyclesPanel(cycles: cycles)
            }
        }
        .background(Color.elevated)
        .task {
            store.trackArtifactTitles(in: artifacts)
            await artifacts.refresh()
            while !Task.isCancelled {
                do {
                    try await Task.sleep(for: .seconds(3))
                } catch {
                    break
                }
                await artifacts.follow()
            }
        }
        .task {
            store.trackDocumentTitles(in: docs)
            await docs.refresh()
            // The detail page follows its own document so it can pause while a sheet is open.
            while !Task.isCancelled {
                do {
                    try await Task.sleep(for: .seconds(3))
                } catch {
                    break
                }
                await docs.refreshList()
            }
        }
        .onChange(of: cid) {
            artifacts.cid = cid
            docs.cid = cid
            Task { await docs.refreshList() }
        }
        .onChange(of: artifacts.followChat) { _, follow in
            guard let follow else { return }
            artifacts.followChat = nil
            let ref = follow.ref
            ThreadArtifacts.shared.remember(instance, ref, slug: follow.slug)
            store.adoptThread(instance, ref)
            screen.openConversation?(ref)
        }
    }

    /// A document changed since the operator last looked.
    private var documentsChanged: Bool {
        docs.listConfirmed && (docs.list?.docs.contains { store.pageMarks.isNew(instance, doc: $0) } ?? false)
    }

    /// An artifact changed since the operator last looked.
    private var artifactsChanged: Bool {
        artifacts.listConfirmed && (artifacts.list?.artifacts.contains { store.pageMarks.isNew(instance, artifact: $0) } ?? false)
    }
}
