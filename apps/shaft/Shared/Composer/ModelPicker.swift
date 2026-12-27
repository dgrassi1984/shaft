import SHAFTKit
import SwiftUI

/// The model answering this chat: for its next message or for the conversation from here on (docs/app-api.md, §7).
/// "Own model" takes the pick back; for one message of a conversation on another model it is named, since only that
/// message goes back to it.
struct ModelPickerView: View {
    let chat: ChatStore
    @Environment(InstancesStore.self) private var store
    @Environment(\.dismiss) private var dismiss
    @State private var menu: ChatModelMenu?
    @State private var loadError: String?
    @State private var saveError: String?
    @State private var once = true
    @State private var model = ""
    @State private var effort = ""
    /// A row or an effort was chosen here: changing what it applies to keeps it.
    @State private var chosen = false
    @State private var query = ""
    @State private var saving = false

    var body: some View {
        VStack(spacing: Design.Space.s12) {
            if let menu {
                Picker("Apply to", selection: $once) {
                    Text("Next message").tag(true)
                    Text("This conversation").tag(false)
                }
                .pickerStyle(.segmented)
                .disabled(saving)
                .onChange(of: once) { if !chosen { selectCurrent() } }
                if menu.choices.count > 12 {
                    TextField("Search models", text: $query)
                        .textFieldStyle(.roundedBorder)
                }
                List {
                    Section {
                        row("", name: String(localized: "\(chat.instance)'s own model"),
                            detail: [menu.own.name, menu.own.effort].compactMap { $0 }.joined(separator: " · "),
                            efforts: [])
                    }
                    ForEach(menu.backends) { backend in
                        let choices = menu.choices.filter {
                            $0.backend == backend.id && (query.isEmpty || $0.name.localizedCaseInsensitiveContains(query))
                        }
                        if !choices.isEmpty {
                            Section(backend.label) {
                                ForEach(choices) { choice in
                                    row(choice.model, name: choice.name, detail: nil, efforts: choice.efforts)
                                }
                            }
                        }
                    }
                }
                .listStyle(.plain)
                .disabled(saving)
                Text("The whole conversation goes along. \(chat.instance)'s own setting, its cycles and its other conversations do not change.")
                    .font(.footnote).foregroundStyle(Color.textSecondary)
            } else if loadError == nil {
                LoadPending("Loading models…")
            }
            LoadWarnings(loadError) { await load() }
            if let saveError {
                Text(saveError).font(.footnote).foregroundStyle(Color.textSecondary)
            }
            HStack {
                Button("Cancel") { dismiss() }
                    .keyboardShortcut(.cancelAction)
                    .disabled(saving)
                Spacer()
                Button("Use") {
                    saving = true
                    saveError = nil
                    let back = once && model.isEmpty && chat.content?.chat?.model != nil ? menu?.own : nil
                    Task {
                        if await chat.setModel(back?.model ?? model, effort: back == nil ? effort : "", once: once) { dismiss() }
                        else { saveError = chat.actionError?.message }
                        saving = false
                    }
                }
                .keyboardShortcut(.defaultAction)
                .buttonStyle(.borderedProminent)
                .disabled(menu == nil || saving)
            }
        }
        .padding(Design.Space.s12)
        #if os(iOS)
        .padding(.top, Design.Space.s12)            // clear of the sheet's grabber
        #endif
        .uxScreen("compose.model_picker")
        .task { await load() }
    }

    private func load() async {
        do {
            let answer = try await store.client.chatModels(chat.instance)
            guard !Task.isCancelled else { return }
            menu = answer
            loadError = nil
            once = chat.content?.chat?.model == nil
            selectCurrent()
        } catch {
            if !Task.isCancelled, let failure = APIError.from(error) { loadError = failure.message }
        }
    }

    private func selectCurrent() {
        let pick = once ? chat.content?.chat?.modelOnce : chat.content?.chat?.model
        model = pick?.model ?? ""
        effort = pick?.effort ?? ""
    }

    private func row(_ id: String, name: String, detail: String?, efforts: [String]) -> some View {
        VStack(alignment: .leading) {
            Button {
                chosen = true
                if model != id {
                    model = id
                    effort = ""
                }
            } label: {
                HStack {
                    VStack(alignment: .leading) {
                        Text(name)
                        if let detail { Text(detail).font(.caption).foregroundStyle(Color.textSecondary) }
                    }
                    Spacer()
                    if model == id { Image(systemName: "checkmark").foregroundStyle(Color.brand) }
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityAddTraits(model == id ? .isSelected : [])
            if model == id && !efforts.isEmpty {
                Picker("Effort", selection: Binding(get: { effort }, set: { effort = $0; chosen = true })) {
                    Text("Automatic").tag("")
                    ForEach(efforts, id: \.self) { Text($0).tag($0) }
                }
            }
        }
    }
}
