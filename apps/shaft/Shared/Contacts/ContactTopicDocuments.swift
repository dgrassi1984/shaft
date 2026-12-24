import SHAFTKit
import SwiftUI

struct ContactTopicDocuments: View {
    @Binding var fields: [ContactTopicInput.Document]
    let instance: String
    let client: APIClient
    var shared: [ContactTopicDocument] = []
    var isDemo = false
    var review: ((ContactTopicDocument) -> Void)?
    @State private var choosing = false

    var body: some View {
        Section {
            // By path, never by place: a row going away still asks its switch for a value.
            ForEach(fields) { document in
                VStack(alignment: .leading, spacing: Design.Space.s8) {
                    Text(verbatim: document.path).font(.body.weight(.medium))
                    if let saved = shared.first(where: { $0.path == document.path }) {
                        Text("Shared \(saved.sharedAt.formatted(date: .abbreviated, time: .shortened))")
                            .font(.subheadline)
                            .foregroundStyle(Color.textSecondary)
                        if saved.state == .changed || saved.state == .missing {
                            Text(saved.state == .changed ? "Changed Since Sharing" : "Missing from the Instance")
                                .font(.subheadline)
                                .foregroundStyle(Color.warning)
                            Button("Review…") { review?(saved) }
                                .accessibilityLabel("Review \(document.path)")
                        } else if saved.state == .unknown {
                            Text("Unknown Document Status").foregroundStyle(Color.warning)
                        }
                    } else {
                        Text("Shares the current version when you save.")
                            .font(.subheadline)
                            .foregroundStyle(Color.textSecondary)
                    }
                    Toggle("Always share the latest version", isOn: follow(document.path))
                        .accessibilityHint("Whatever the instance writes in \(document.path) later can be told to this contact.")
                        .disabled(isDemo)
                    if !isDemo {
                        Button("Remove Document", role: .destructive) {
                            let path = document.path
                            fields.removeAll { $0.path == path }
                        }
                        .accessibilityLabel("Remove \(document.path)")
                    }
                }
                // One tap in a form's row presses every button in it, Remove too, unless each has a style of its own.
                .buttonStyle(.borderless)
            }
            if !isDemo {
                // The sheet hangs from this one row: a form hands a section's modifiers to each of its rows, and their
                // sheets closed the editor around them.
                Button("Choose Documents…") { choosing = true }.disabled(instance.isEmpty)
                    .sheet(isPresented: $choosing) {
                        ContactDocumentPicker(instance: instance, client: client, selected: fields) { fields = $0 }
                            .id(instance)
                    }
            }
        } header: {
            Text("Documents")
        } footer: {
            if !fields.isEmpty {
                VStack(alignment: .leading, spacing: Design.Space.s4) {
                    Text("Anything in these documents can be told to this contact.")
                    Text("With Always Share the Latest Version on, whatever the instance writes there later can be told to this contact.")
                }
                .foregroundStyle(Color.textSecondary)
            }
        }
        .listRowBackground(Color.elevated)
    }
}

extension ContactTopicDocuments {
    private func follow(_ path: String) -> Binding<Bool> {
        Binding(get: { fields.first { $0.path == path }?.follow ?? false }, set: { on in
            if let place = fields.firstIndex(where: { $0.path == path }) { fields[place].follow = on }
        })
    }
}

private struct ContactDocumentPicker: View {
    let instance: String
    let client: APIClient
    let save: ([ContactTopicInput.Document]) -> Void
    @State private var selected: [ContactTopicInput.Document]
    @State private var documents: [DocEntry]?
    @State private var search = ""
    @State private var error: String?
    @State private var retry = 0
    @Environment(\.dismiss) private var dismiss

    init(instance: String, client: APIClient, selected: [ContactTopicInput.Document],
         save: @escaping ([ContactTopicInput.Document]) -> Void) {
        self.instance = instance
        self.client = client
        self.save = save
        _selected = State(initialValue: selected)
    }

    var body: some View {
        NavigationStack {
            Group {
                Section {
                    TextField("Search Documents", text: $search)
                    Text("\(selected.count) of 10 selected").foregroundStyle(Color.textSecondary)
                }
                .listRowBackground(Color.elevated)
                Section {
                    if let documents {
                        let matches = documents.filter { search.isEmpty || $0.path.localizedStandardContains(search) }
                        if matches.isEmpty {
                            Text(search.isEmpty ? "No Documents" : "No Matching Documents")
                                .foregroundStyle(Color.textSecondary)
                        }
                        ForEach(matches) { document in
                            let included = selected.contains { $0.path == document.path }
                            Toggle(isOn: Binding(get: { included }, set: { on in
                                if on { selected.append(.init(path: document.path)) }
                                else { selected.removeAll { $0.path == document.path } }
                            })) {
                                VStack(alignment: .leading, spacing: Design.Space.s4) {
                                    Text(verbatim: document.path)
                                    if document.tooBig {
                                        Text("Too Large to Share").font(.footnote).foregroundStyle(Color.textSecondary)
                                    }
                                }
                            }
                            .disabled(!included && (document.tooBig || selected.count >= 10))
                        }
                    } else if let error {
                        Text(verbatim: error).foregroundStyle(Color.warning)
                        Button("Try Again") { retry += 1 }
                    } else {
                        ProgressView("Loading documents…")
                    }
                }
                .listRowBackground(Color.elevated)
            }
            .settingsForm()
            .uxScreen("contact.documents.picker")
            .navigationTitle("Choose Documents")
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Done") {
                        save(selected)
                        dismiss()
                    }
                }
            }
        }
        .sheetFrame(minWidth: 360, minHeight: 360)
        .task(id: retry) {
            error = nil
            do {
                documents = try await client.docs(instance).docs
            } catch {
                if !Task.isCancelled { self.error = APIError.from(error)?.message ?? error.localizedDescription }
            }
        }
    }
}
