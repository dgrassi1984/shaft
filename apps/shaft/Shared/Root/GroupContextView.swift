import SHAFTKit
import SwiftUI
import UniformTypeIdentifiers

/// The group whose context a sheet shows.
struct GroupContextTarget: Identifiable, Hashable {
    let instance: String
    let group: String
    var id: String { "\(instance)/\(group)" }
}

/// Context… of a group (docs/app-api.md §3.2): what the operator gives every thread in it. Instructions, sources and
/// confirmed decisions, nothing of which comes from the threads by itself.
struct GroupContextSheet: View {
    let target: GroupContextTarget
    @State private var context: GroupContextStore
    @State private var instructions = ""
    /// The instructions the text field started from: what is unsaved is what differs from them.
    @State private var loaded: String?
    @State private var link = ""
    @State private var sharedPath = ""
    @State private var picking: Picking?
    @State private var importing = false
    @State private var fileProblem: String?
    @State private var writing: Writing?
    @State private var leaving = false
    @Environment(InstancesStore.self) private var store
    @Environment(\.dismiss) private var dismiss

    enum Picking: String, Identifiable {
        case document, artifact
        var id: String { rawValue }
    }

    /// A decision being written: an existing one, or a new one (no id).
    private struct Writing: Identifiable {
        var id: String?
        var text = ""
    }

    init(target: GroupContextTarget, client: APIClient) {
        self.target = target
        _context = State(initialValue: GroupContextStore(client: client, instance: target.instance, group: target.group))
    }

    private var unsaved: Bool { loaded != nil && instructions != loaded }

    var body: some View {
        NavigationStack {
            Form {
                if let content = context.content {
                    Section {
                        if let problem = fileProblem ?? context.error?.message {
                            Label(problem, systemImage: "exclamationmark.triangle").foregroundStyle(Color.warning)
                        }
                        Text("Every thread in this group gets it, from its next reply. Only what you write or confirm here is in it.")
                            .foregroundStyle(Color.textSecondary)
                    }
                    instructionsSection
                    sourcesSection(content.sources)
                    decisionsSection(content.decisions)
                } else if let error = context.error {
                    Section {
                        Text(error.message).foregroundStyle(Color.warning)
                        Button("Try again") { Task { await load() } }
                    }
                } else {
                    Section { ProgressView() }
                }
            }
            .disabled(context.saving)
            .navigationTitle(context.content?.group.name ?? String(localized: "Context"))
            #if os(iOS)
            .navigationBarTitleDisplayMode(.inline)
            #endif
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("Done") { if unsaved { leaving = true } else { dismiss() } }
                }
            }
            .interactiveDismissDisabled(unsaved)
            .confirmationDialog("Save the instructions?", isPresented: $leaving, titleVisibility: .visible) {
                Button("Save") { Task { if await saveInstructions() { dismiss() } } }
                Button("Discard Changes", role: .destructive) { dismiss() }
                Button("Cancel", role: .cancel) {}
            }
            .sheet(item: $picking) { kind in
                GroupSourcePicker(instance: target.instance, kind: kind, client: store.client) { ref, title in
                    change { await $0.addSource(kind: kind.rawValue, ref: ref, title: title) }
                }
            }
            .fileImporter(isPresented: $importing, allowedContentTypes: [.item]) { result in
                if case .success(let url) = result { upload(url) }
            }
            .sheet(item: $writing) { decision in
                DecisionSheet(title: decision.id == nil ? "New Decision" : "Edit the Decision",
                              group: context.content?.group.name ?? "", text: decision.text) { text in
                    let saved = if let id = decision.id { await context.editDecision(id, text) } else { await context.addDecision(text) }
                    await store.refreshThreads(target.instance)
                    return saved ? nil : context.error
                }
            }
        }
        .sheetFrame(minWidth: 560, minHeight: 560)
        .task { await load() }
    }

    private var instructionsSection: some View {
        Section {
            TextField("For example: use version 3 of the plan; amounts in thousands of euros.", text: $instructions, axis: .vertical)
                .lineLimit(3...12)
                .labelsHidden()
                .accessibilityLabel("Instructions")
            if unsaved { Button("Save") { Task { await saveInstructions() } }.rowTextButton() }
        } header: {
            Text("Instructions")
        }
    }

    private func sourcesSection(_ sources: [GroupContext.Source]) -> some View {
        Section {
            ForEach(sources) { source in
                HStack(alignment: .firstTextBaseline, spacing: Design.Space.s8) {
                    Image(systemName: Self.symbol(source.kind)).foregroundStyle(Color.textSecondary).accessibilityHidden(true)
                    VStack(alignment: .leading, spacing: Design.Space.s4) {
                        Text(source.title).foregroundStyle(source.available ? Color.textPrimary : Color.textSecondary)
                        if source.title != source.ref {
                            Text(source.ref).font(.caption).foregroundStyle(Color.textSecondary)
                                .lineLimit(2).truncationMode(.middle)
                        }
                        if !source.available {
                            Label(source.why.map { String(localized: "Not accessible: \($0)") } ?? String(localized: "Not accessible"),
                                  systemImage: "exclamationmark.triangle")
                                .font(.caption).foregroundStyle(Color.warning)
                        }
                    }
                    Spacer(minLength: 0)
                    removeButton("Remove \(source.title)") { await $0.removeSource(source.id) }
                }
                .accessibilityElement(children: .contain)
            }
            Menu {
                Button { picking = .document } label: { Label("Document…", systemImage: "doc.text") }
                Button { picking = .artifact } label: { Label("Artifact…", systemImage: "chart.bar.doc.horizontal") }
                Button { importing = true } label: { Label("File…", systemImage: "paperclip") }
            } label: {
                Label("Add a Source", systemImage: "plus")
            }
            addressRow("https://…", text: $link, label: "Link", kind: "link")
            addressRow("shared/<folder>/…", text: $sharedPath, label: "Path in a shared folder", kind: "shared")
        } header: {
            Text("Sources")
        } footer: {
            Text("\(target.instance) reads a source when it needs it, with the access it has at that moment. Adding one here gives it no new access.")
                .foregroundStyle(Color.textSecondary)
        }
    }

    private func addressRow(_ prompt: String, text: Binding<String>, label: LocalizedStringKey, kind: String) -> some View {
        let value = text.wrappedValue.trimmingCharacters(in: .whitespacesAndNewlines)
        func add() {
            guard !value.isEmpty else { return }
            change { context in
                let added = await context.addSource(kind: kind, ref: value)
                if added { text.wrappedValue = "" }
                return added
            }
        }
        return HStack {
            TextField(label, text: text, prompt: Text(verbatim: prompt))
                .labelsHidden()
                .autocorrectionDisabled()
                #if os(iOS)
                .textInputAutocapitalization(.never)
                .keyboardType(.URL)
                #endif
                .accessibilityLabel(Text(label))
                .onSubmit(add)
            Button("Add", action: add).buttonStyle(.borderless).disabled(value.isEmpty)
        }
    }

    private func decisionsSection(_ decisions: [GroupContext.Decision]) -> some View {
        Section {
            ForEach(decisions) { decision in
                HStack(alignment: .firstTextBaseline, spacing: Design.Space.s8) {
                    VStack(alignment: .leading, spacing: Design.Space.s4) {
                        Text(decision.text).textSelection(.enabled)
                        Text(Self.origin(decision)).font(.caption).foregroundStyle(Color.textSecondary)
                    }
                    Spacer(minLength: 0)
                    Button { write(decision) } label: { Image(systemName: "pencil") }
                        .buttonStyle(.borderless)
                        .accessibilityLabel("Edit the decision")
                    removeButton("Remove the decision") { await $0.removeDecision(decision.id) }
                }
            }
            Button { write(nil) } label: { Label("Add a Decision", systemImage: "plus") }.rowTextButton()
        } header: {
            Text("Confirmed decisions")
        } footer: {
            Text("You can also confirm one from a message in a thread of this group: Confirm as Decision… in the message's menu.")
                .foregroundStyle(Color.textSecondary)
        }
    }

    private func removeButton(_ label: LocalizedStringKey,
                              _ remove: @escaping (GroupContextStore) async -> Bool) -> some View {
        Button { change(remove) } label: { Image(systemName: "minus.circle").foregroundStyle(Color.danger) }
            .buttonStyle(.borderless)
            .accessibilityLabel(label)
    }

    private func write(_ decision: GroupContext.Decision?) {
        writing = Writing(id: decision?.id, text: decision?.text ?? "")
    }

    private func load() async {
        await context.load()
        if loaded == nil, let content = context.content { (instructions, loaded) = (content.instructions, content.instructions) }
    }

    /// A refusal keeps the typed text: it is compared with what the other device saved only when saved again.
    @discardableResult private func saveInstructions() async -> Bool {
        let text = instructions
        let saved = await context.setInstructions(text)
        if saved { (instructions, loaded) = (context.content?.instructions ?? text, context.content?.instructions ?? text) }
        await store.refreshThreads(target.instance)
        return saved
    }

    private func change(_ change: @escaping (GroupContextStore) async -> Bool) {
        fileProblem = nil
        Task {
            _ = await change(context)
            await store.refreshThreads(target.instance)      // the chats' Context line counts what changed
        }
    }

    private func upload(_ url: URL) {
        let scoped = url.startAccessingSecurityScopedResource()
        defer { if scoped { url.stopAccessingSecurityScopedResource() } }
        do {
            let data = try Data(contentsOf: url)
            let type = UTType(filenameExtension: url.pathExtension)?.preferredMIMEType ?? "application/octet-stream"
            change { await $0.addFile(name: url.lastPathComponent, data: data, type: type) }
        } catch {
            fileProblem = String(localized: "Could not read \(url.lastPathComponent): \(error.localizedDescription)")
        }
    }

    private static func symbol(_ kind: String) -> String {
        switch kind {
        case "document": "doc.text"
        case "artifact": "chart.bar.doc.horizontal"
        case "shared": "folder"
        case "link": "link"
        default: "paperclip"
        }
    }

    private static func origin(_ decision: GroupContext.Decision) -> String {
        let when = decision.confirmed.map { $0.formatted(date: .abbreviated, time: .omitted) } ?? ""
        guard let from = decision.from else { return when }
        return String(localized: "\(when), in \u{201C}\(from.title)\u{201D}")
    }
}

/// Choose one of the instance's documents or artifacts as a source.
private struct GroupSourcePicker: View {
    let instance: String
    let kind: GroupContextSheet.Picking
    let client: APIClient
    let choose: (_ ref: String, _ title: String) -> Void
    @State private var rows: [(ref: String, title: String)]?
    @State private var search = ""
    @State private var error: String?
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            Form {
                Section { TextField("Search", text: $search) }
                Section {
                    if let rows {
                        let shown = rows.filter { ThreadSearch.matches(search, $0.title, $0.ref) }
                        if shown.isEmpty { Text("Nothing here").foregroundStyle(Color.textSecondary) }
                        ForEach(shown, id: \.ref) { row in
                            Button {
                                choose(row.ref, row.title)
                                dismiss()
                            } label: {
                                VStack(alignment: .leading, spacing: Design.Space.s4) {
                                    Text(row.title).foregroundStyle(Color.textPrimary)
                                    if row.title != row.ref {
                                        Text(row.ref).font(.caption).foregroundStyle(Color.textSecondary)
                                    }
                                }
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)
                        }
                    } else if let error {
                        Text(error).foregroundStyle(Color.warning)
                        Button("Try again") { Task { await load() } }
                    } else {
                        ProgressView()
                    }
                }
            }
            .navigationTitle(kind == .document ? "Choose a Document" : "Choose an Artifact")
            #if os(iOS)
            .navigationBarTitleDisplayMode(.inline)
            #endif
            .toolbar { ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } } }
        }
        .sheetFrame(minWidth: 420, minHeight: 420)
        .task { await load() }
    }

    private func load() async {
        error = nil
        do {
            switch kind {
            case .document: rows = try await client.docs(instance).docs.map { ($0.path, $0.title) }
            case .artifact: rows = try await client.artifacts(instance).artifacts.map { ($0.slug, $0.title) }
            }
        } catch {
            if !Task.isCancelled { self.error = APIError.from(error)?.message ?? error.localizedDescription }
        }
    }
}

/// "Context: Business plan" over a chat whose group has one: what the next reply is given, and whether a source of it
/// cannot be read now. Opens it.
struct GroupContextLine: View {
    let group: CustomThreadGroup
    let open: () -> Void

    var body: some View {
        if let context = group.context {
            Button(action: open) {
                HStack(spacing: Design.Space.s4) {
                    Image(systemName: "folder").accessibilityHidden(true)
                    Text("Context: \(group.name)").lineLimit(1)
                    if context.unavailable > 0 {
                        Label(context.unavailable == 1 ? "1 source not accessible"
                                                       : "\(context.unavailable) sources not accessible",
                              systemImage: "exclamationmark.triangle")
                            .foregroundStyle(Color.warning).lineLimit(1)
                    }
                }
                .font(Design.Text.pill)
                .foregroundStyle(Color.textSecondary)
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.vertical, Design.Space.s8)
                .quietHitArea()
            }
            .buttonStyle(.plain)
            .stripColumn()
            .background(Color.canvas)
            .accessibilityHint("Opens the group's context")
        }
    }
}

/// A decision's words, before they are saved: what a message said (Confirm as Decision…), for the operator to cut to
/// what was decided, one written anew, or one being corrected. `save` answers why it was refused, nil once saved.
struct DecisionSheet: View {
    let title: LocalizedStringKey
    let group: String
    let save: (String) async -> APIError?
    @State private var text: String
    @State private var saving = false
    @State private var problem: String?
    @Environment(\.dismiss) private var dismiss

    static let limit = 1000

    init(title: LocalizedStringKey, group: String, text: String, save: @escaping (String) async -> APIError?) {
        (self.title, self.group, self.save) = (title, group, save)
        _text = State(initialValue: text)
    }

    private var trimmed: String { text.trimmingCharacters(in: .whitespacesAndNewlines) }

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    TextField("Decision", text: $text, axis: .vertical).lineLimit(4...14).labelsHidden()
                } footer: {
                    VStack(alignment: .leading, spacing: Design.Space.s4) {
                        Text("Every thread in \u{201C}\(group)\u{201D} gets it, from its next reply. Keep only what was decided.")
                        if trimmed.unicodeScalars.count > Self.limit {
                            Text("\(trimmed.unicodeScalars.count) of \(Self.limit) characters").foregroundStyle(Color.warning)
                        }
                        if let problem { Text(problem).foregroundStyle(Color.warning) }
                    }
                    .foregroundStyle(Color.textSecondary)
                }
            }
            .disabled(saving)
            .navigationTitle(Text(title))
            #if os(iOS)
            .navigationBarTitleDisplayMode(.inline)
            #endif
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Confirm", action: confirm)
                        .disabled(trimmed.isEmpty || trimmed.unicodeScalars.count > Self.limit || saving)
                }
            }
        }
        .sheetFrame(minWidth: 440, minHeight: 300)
    }

    private func confirm() {
        saving = true
        Task {
            if let refused = await save(trimmed) {
                problem = refused.message
                saving = false
            } else {
                dismiss()
            }
        }
    }
}
