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
/// confirmed decisions, people and open questions, including proposals the operator can confirm.
struct GroupContextSheet: View {
    let target: GroupContextTarget
    @State private var context: GroupContextStore
    @State private var instructions = ""
    @State private var dictation = FieldDictation()
    @State private var finishingInstructions = false
    @State private var cancelledInstructions = false
    /// The instructions the text field started from: what is unsaved is what differs from them.
    @State private var loaded: String?
    @State private var link = ""
    @State private var sharedPath = ""
    @State private var picking: Picking?
    @State private var importing = false
    @State private var fileProblem: String?
    @State var writing: Writing?
    @State private var leaving = false
    @Environment(InstancesStore.self) private var store
    @Environment(\.dismiss) private var dismiss

    enum Picking: String, Identifiable {
        case document, artifact
        var id: String { rawValue }
    }

    struct Writing: Identifiable {
        let id = UUID()
        let title: LocalizedStringKey
        var kind = GroupEntryKind.decision
        var text = ""
        var name = ""
        var reference: String?
        var confirming = false
        let save: @MainActor (GroupContextStore, String, String) async -> Bool
    }

    init(target: GroupContextTarget, client: APIClient) {
        self.target = target
        _context = State(initialValue: GroupContextStore(client: client, instance: target.instance, group: target.group))
    }

    private var unsaved: Bool { loaded != nil && instructions != loaded }
    private var needsInstructionsSave: Bool { unsaved || dictation.hasPendingAudio }
    private var canSaveInstructions: Bool { needsInstructionsSave && !finishingInstructions && !context.saving }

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
                    if content.people != nil, let proposals = content.proposals, !proposals.isEmpty {
                        proposalsSection(proposals, content: content)
                    }
                    instructionsSection
                    sourcesSection(content.sources)
                    decisionsSection(content.decisions, memory: content.people != nil)
                    if let people = content.people {
                        questionsSection(content.questions ?? [])
                        peopleSection(people)
                        if let replaced = content.replaced, !replaced.isEmpty {
                            replacedSection(replaced, decisions: content.decisions)
                        }
                    }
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
            .uxScreen("group.context")
            .navigationTitle(context.content?.group.name ?? String(localized: "Context"))
            #if os(iOS)
            .navigationBarTitleDisplayMode(.inline)
            #endif
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("Done") {
                        if needsInstructionsSave { leaving = true }
                        else { discardAndLeave() }
                    }
                }
            }
            .interactiveDismissDisabled(needsInstructionsSave || finishingInstructions)
            .confirmationDialog("Save the instructions?", isPresented: $leaving, titleVisibility: .visible) {
                Button("Save") { saveInstructions(andDismiss: true) }
                    .disabled(!canSaveInstructions)
                Button("Discard Changes", role: .destructive, action: discardAndLeave)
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
            .sheet(item: $writing) { entry in
                DecisionSheet(title: entry.title, instance: target.instance, group: context.content?.group.name ?? "",
                              text: entry.text, kind: entry.kind, name: entry.name, reference: entry.reference,
                              confirming: entry.confirming) { text, name in
                    let saved = await entry.save(context, text, name)
                    await store.refreshThreads(target.instance)
                    return saved ? nil : context.error
                }
            }
        }
        .sheetFrame(minWidth: 560, minHeight: 560)
        .staysThroughQuit()
        .task { await load() }
    }

    private var instructionsSection: some View {
        Section {
            HStack(alignment: .bottom, spacing: Design.Space.s4) {
                TextField("For example: use version 3 of the plan; amounts in thousands of euros.", text: $instructions, axis: .vertical)
                    .lineLimit(3...12)
                    .labelsHidden()
                    .accessibilityLabel("Instructions")
                DictateButton(dictation, text: $instructions, instance: target.instance)
            }
            .disabled(finishingInstructions)
            if needsInstructionsSave {
                Button("Save") { saveInstructions() }
                    .rowTextButton()
                    .disabled(!canSaveInstructions)
            }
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

    private func decisionsSection(_ decisions: [GroupContext.Decision], memory: Bool) -> some View {
        Section {
            ForEach(decisions) { decision in
                HStack(alignment: .firstTextBaseline, spacing: Design.Space.s8) {
                    VStack(alignment: .leading, spacing: Design.Space.s4) {
                        Text(decision.text).textSelection(.enabled)
                        Text(Self.origin(decision.confirmed, decision.from)).font(.caption).foregroundStyle(Color.textSecondary)
                        if memory, let answers = decision.answers {
                            Text("Answers: \(answers)").font(.caption).foregroundStyle(Color.textSecondary)
                        }
                    }
                    Spacer(minLength: 0)
                    if memory {
                        actionsMenu(decision.text) {
                            Button("Edit…", systemImage: "pencil") { write(decision) }
                            Button("Replace…", systemImage: "arrow.triangle.swap") {
                                writing = Writing(title: "Replace the Decision", reference: decision.text) { context, text, _ in
                                    await context.addDecision(text, about: decision.id)
                                }
                            }
                            Button("Remove", systemImage: "minus.circle", role: .destructive) {
                                change { await $0.removeDecision(decision.id) }
                            }
                        }
                    } else {
                        Button { write(decision) } label: { Image(systemName: "pencil") }
                            .buttonStyle(.borderless)
                            .accessibilityLabel("Edit the decision")
                        removeButton("Remove the decision") { await $0.removeDecision(decision.id) }
                    }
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

    func removeButton(_ label: LocalizedStringKey,
                      _ remove: @escaping (GroupContextStore) async -> Bool) -> some View {
        Button { change(remove) } label: { Image(systemName: "minus.circle").foregroundStyle(Color.danger) }
            .buttonStyle(.borderless)
            .accessibilityLabel(label)
    }

    private func write(_ decision: GroupContext.Decision?) {
        writing = Writing(title: decision == nil ? "New Decision" : "Edit the Decision",
                          text: decision?.text ?? "") { context, text, _ in
            if let decision { await context.editDecision(decision.id, text) }
            else { await context.addDecision(text) }
        }
    }

    private func load() async {
        await context.load()
        if loaded == nil, let content = context.content { (instructions, loaded) = (content.instructions, content.instructions) }
    }

    private func stopInstructionsDictation() {
        cancelledInstructions = true
        dictation.stopNow()
    }

    private func discardAndLeave() {
        stopInstructionsDictation()
        dismiss()
    }

    /// A refusal keeps the typed text: it is compared with what the other device saved only when saved again.
    private func saveInstructions(andDismiss: Bool = false) {
        guard canSaveInstructions else { return }
        cancelledInstructions = false
        dictation.hold($instructions)
        finishingInstructions = true
        Task {
            defer { finishingInstructions = false }
            guard await dictation.finishForSend(timeout: .seconds(4)), !cancelledInstructions else { return }
            guard unsaved else {
                if andDismiss { discardAndLeave() }
                return
            }
            let text = instructions
            let saved = await context.setInstructions(text)
            if saved { (instructions, loaded) = (context.content?.instructions ?? text, context.content?.instructions ?? text) }
            await store.refreshThreads(target.instance)
            if saved, andDismiss, !cancelledInstructions { dismiss() }
        }
    }

    func change(_ change: @escaping (GroupContextStore) async -> Bool) {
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

    static func origin(_ date: Date?, _ from: GroupContext.Origin?) -> String {
        let when = date.map { $0.formatted(date: .abbreviated, time: .omitted) } ?? ""
        guard let from else { return when }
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
            .uxScreen("group.source.picker")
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
                    if let proposals = context.proposals, proposals > 0 {
                        Text(proposals == 1 ? "1 to confirm" : "\(proposals) to confirm")
                            .foregroundStyle(Color.warning).lineLimit(1)
                    }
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

enum GroupEntryKind {
    case decision, question, person

    var field: LocalizedStringKey {
        switch self {
        case .decision: "Decision"
        case .question: "Open question"
        case .person: "Note"
        }
    }

    var limit: Int { self == .person ? 500 : 1000 }
}

/// An entry's words, before they are saved: what a message said (Confirm as Decision…), for the operator to cut to
/// what was decided, one written anew, or one being corrected. `save` answers why it was refused, nil once saved.
struct DecisionSheet: View {
    let title: LocalizedStringKey
    let instance: String
    let group: String
    let kind: GroupEntryKind
    let reference: String?
    let confirming: Bool
    let save: @MainActor (String, String) async -> APIError?
    @State private var text: String
    @State private var name: String
    @State private var dictation = FieldDictation()
    @State private var finishing = false
    @State private var cancelled = false
    @State private var saving = false
    @State private var problem: String?
    @Environment(\.dismiss) private var dismiss

    init(title: LocalizedStringKey, instance: String, group: String, text: String, kind: GroupEntryKind = .decision,
         name: String = "", reference: String? = nil, confirming: Bool = false,
         save: @escaping @MainActor (String, String) async -> APIError?) {
        (self.title, self.instance, self.group, self.kind, self.reference, self.confirming, self.save) =
            (title, instance, group, kind, reference, confirming, save)
        _text = State(initialValue: text)
        _name = State(initialValue: name)
    }

    private var trimmed: String { text.trimmingCharacters(in: .whitespacesAndNewlines) }
    private var trimmedName: String { name.trimmingCharacters(in: .whitespacesAndNewlines) }
    private func valid(allowPendingAudio: Bool = false) -> Bool {
        guard trimmed.unicodeScalars.count <= kind.limit else { return false }
        if kind == .person {
            return !trimmedName.isEmpty && trimmedName.unicodeScalars.count <= 200 && !trimmedName.contains(where: \.isNewline)
        }
        return !trimmed.isEmpty || (allowPendingAudio && dictation.hasPendingAudio)
    }

    private var canConfirm: Bool { !saving && !finishing && valid(allowPendingAudio: true) }

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    if let reference {
                        Text(reference).foregroundStyle(Color.textSecondary).textSelection(.enabled)
                    }
                    if kind == .person {
                        TextField("Name", text: $name)
                    }
                    HStack(alignment: .bottom, spacing: Design.Space.s4) {
                        TextField(kind.field, text: $text, axis: .vertical).lineLimit(4...14)
                            .labelsHidden().accessibilityLabel(Text(kind.field))
                        DictateButton(dictation, text: $text, instance: instance)
                    }
                    .disabled(finishing)
                } footer: {
                    VStack(alignment: .leading, spacing: Design.Space.s4) {
                        Text("Every thread in \u{201C}\(group)\u{201D} gets it, from its next reply.")
                        if kind == .decision { Text("Keep only what was decided.") }
                        if kind == .question { Text("Keep only the open question.") }
                        if kind == .person, trimmedName.unicodeScalars.count > 200 {
                            Text("Name: \(trimmedName.unicodeScalars.count) of 200 characters").foregroundStyle(Color.warning)
                        }
                        if trimmed.unicodeScalars.count > kind.limit {
                            Text("\(trimmed.unicodeScalars.count) of \(kind.limit) characters").foregroundStyle(Color.warning)
                        }
                        if let problem { Text(problem).foregroundStyle(Color.warning) }
                    }
                    .foregroundStyle(Color.textSecondary)
                }
            }
            .disabled(saving)
            .uxScreen("group.decision")
            .navigationTitle(Text(title))
            #if os(iOS)
            .navigationBarTitleDisplayMode(.inline)
            #endif
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") {
                        stopDictation()
                        dismiss()
                    }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button(kind == .decision || confirming ? "Confirm" : "Save", action: confirm)
                        .disabled(!canConfirm)
                }
            }
        }
        .sheetFrame(minWidth: 440, minHeight: 300)
        .staysThroughQuit()
        .interactiveDismissDisabled(finishing || saving)          // a refusal is said here
    }

    private func stopDictation() {
        cancelled = true
        dictation.stopNow()
    }

    private func confirm() {
        guard canConfirm else { return }
        cancelled = false
        dictation.hold($text)
        finishing = true
        Task {
            guard await dictation.finishForSend(timeout: .seconds(4)), !cancelled else {
                finishing = false
                return
            }
            finishing = false
            guard valid() else { return }
            saving = true
            if let refused = await save(trimmed, trimmedName) {
                problem = refused.message
                saving = false
            } else {
                dismiss()
            }
        }
    }
}
