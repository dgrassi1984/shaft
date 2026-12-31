import SHAFTKit
import SwiftUI

/// The supervisor's settings as a fresh server process reads them.
struct SupervisorSettingsPane: View {
    let client: APIClient
    @State private var settings: [SupervisorSetting]?
    @State private var query = ""
    @State private var editing: Edit?
    @State private var value = ""
    @State private var saving = false
    @State private var said: String?
    @State private var loadError: String?
    @State private var changeError: String?

    private struct Edit: Identifiable {
        let setting: SupervisorSetting
        var id: String { setting.name }
    }

    var body: some View {
        Group {
            if let said {
                Section { Text(said).foregroundStyle(Color.textSecondary) }
                    .listRowBackground(Color.elevated)
            }
            if let loadError {
                Section {
                    Text(loadError).foregroundStyle(Color.warning)
                    Button("Try again") { Task { await load() } }
                }
                .listRowBackground(Color.elevated)
            }
            if let settings {
                settingSections(settings)
            } else if loadError == nil {
                Section { ProgressView("Loading settings…") }
                    .listRowBackground(Color.elevated)
            }
        }
        .settingsForm()
        .uxSearchable(text: $query, prompt: Text("Search settings"))
        .task { await load() }
        .sheet(item: $editing) { edit in editor(edit.setting) }
    }

    @ViewBuilder
    private func settingSections(_ settings: [SupervisorSetting]) -> some View {
        let search = query.trimmingCharacters(in: .whitespacesAndNewlines)
        let shown = settings.filter {
            search.isEmpty || $0.name.localizedStandardContains(search) || $0.help.localizedStandardContains(search)
        }
        let grouped = Dictionary(grouping: shown, by: \.group)
        var seen = Set<String>()
        let groups = shown.map(\.group).filter { seen.insert($0).inserted }
        ForEach(groups, id: \.self) { group in
            Section(group) {
                ForEach(grouped[group] ?? [], id: \.name) { setting in
                    if setting.web, setting.env == nil {
                        Button {
                            value = setting.value
                            changeError = nil
                            editing = Edit(setting: setting)
                        } label: {
                            HStack(spacing: Design.Space.s8) {
                                row(setting)
                                Spacer()
                                Image(systemName: "chevron.right")
                                    .font(.caption)
                                    .foregroundStyle(Color.textSecondary)
                            }
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                    } else {
                        row(setting)
                    }
                }
            }
            .listRowBackground(Color.elevated)
        }
        if groups.isEmpty, !search.isEmpty {
            Section { Text("No results for “\(search)”").foregroundStyle(Color.textSecondary) }
                .listRowBackground(Color.elevated)
        }
    }

    private func row(_ setting: SupervisorSetting) -> some View {
        VStack(alignment: .leading, spacing: Design.Space.s4) {
            Text(setting.name).font(.caption.monospaced())
            Text(setting.help).font(.caption).foregroundStyle(Color.textSecondary)
            HStack(spacing: Design.Space.s8) {
                Text(setting.value.isEmpty ? "“”" : setting.value)
                Text(setting.source)
                    .font(.caption)
                    .foregroundStyle(Color.textSecondary)
                    .padding(.horizontal, Design.Space.s8)
                    .padding(.vertical, Design.Space.s4)
                    .background(Color.canvas, in: Capsule())
                    .fixedSize()
            }
            if !setting.notLive.isEmpty {
                let services = setting.notLive.joined(separator: ", ")
                Text(setting.notLive.count == 1
                     ? "Not live in \(services): restart it" : "Not live in \(services): restart them")
                    .font(.caption)
                    .foregroundStyle(Color.warning)
            }
            if !setting.web {
                Text("Set from a terminal only").font(.caption).foregroundStyle(Color.textSecondary)
            }
            if setting.env != nil {
                Text("Set in the server's environment").font(.caption).foregroundStyle(Color.textSecondary)
            }
        }
    }

    private func editor(_ setting: SupervisorSetting) -> some View {
        let current = settings?.first { $0.name == setting.name }
        let canSave = current?.web == true && current?.env == nil && current?.inFile == setting.inFile
        return NavigationStack {
            Group {
                Section {
                    TextField("Value", text: $value, axis: .vertical)
                        .autocorrectionDisabled()
                        #if os(iOS)
                        .keyboardType(setting.kind == "int" ? .numberPad : .default)
                        .textInputAutocapitalization(.never)
                        #endif
                    if setting.kind == "model", !setting.choices.isEmpty {
                        Picker("Models", selection: $value) {
                            if !setting.choices.contains(value) {
                                Text("Custom").tag(value)
                            }
                            ForEach(setting.choices, id: \.self) { choice in
                                Text(choice).tag(choice)
                            }
                        }
                        .pickerStyle(.menu)
                    } else if setting.kind == "models", !setting.choices.isEmpty {
                        Text("Choices: \(setting.choices.joined(separator: ", "))")
                            .font(.caption)
                            .foregroundStyle(Color.textSecondary)
                    }
                } header: {
                    Text(setting.name)
                } footer: {
                    Text(setting.help).foregroundStyle(Color.textSecondary)
                }
                .listRowBackground(Color.elevated)
                .disabled(saving)
                if let changeError {
                    Section {
                        Text(changeError).foregroundStyle(Color.warning)
                        if let loadError {
                            Text(loadError).foregroundStyle(Color.warning)
                        } else if !canSave {
                            Text("Reopen this setting to see its current value.").foregroundStyle(Color.textSecondary)
                        }
                    }
                    .listRowBackground(Color.elevated)
                }
                if setting.inFile != nil {
                    Section {
                        Button("Use default") { save(setting, value: nil) }
                            .disabled(saving || !canSave || loadError != nil)
                    }
                    .listRowBackground(Color.elevated)
                }
            }
            .settingsForm()
            .uxScreen("settings.supervisor.editor")
            .navigationTitle("Edit setting")
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { editing = nil }.disabled(saving)
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Save") { save(setting, value: value) }.disabled(saving || !canSave || loadError != nil)
                }
            }
        }
        .interactiveDismissDisabled(saving)
        #if os(macOS)
        .frame(minWidth: 480, minHeight: 300)
        #endif
        .staysThroughQuit()
    }

    private func load() async {
        do {
            settings = try await client.supervisorSettings().settings
            loadError = nil
        } catch {
            loadError = APIError.from(error)?.message ?? error.localizedDescription
        }
    }

    private func save(_ setting: SupervisorSetting, value: String?) {
        guard !saving else { return }
        saving = true
        said = nil
        changeError = nil
        Task {
            defer { saving = false }
            do {
                let saved = try await client.setSupervisorSetting(key: setting.name, value: value, saw: setting.inFile)
                settings = saved.settings
                said = saved.said
                editing = nil
            } catch {
                let failure = APIError.from(error)
                changeError = failure?.message ?? error.localizedDescription
                if failure?.status == 409 {
                    // the setting as it is now: Save compares with this, and the value typed stays to save again
                    await load()
                    if let fresh = settings?.first(where: { $0.name == setting.name }) { editing = Edit(setting: fresh) }
                }
            }
        }
    }
}
