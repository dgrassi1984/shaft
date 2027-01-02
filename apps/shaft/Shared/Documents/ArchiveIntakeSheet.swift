import SHAFTKit
import SwiftUI

struct ArchiveIntakeTarget {
    let instance: String
    let kind: ArchiveIntake.Kind
    let path: String
}

extension DocumentArchiveMembership {
    func holds(_ target: ArchiveIntakeTarget) -> Bool {
        switch target.kind {
        case .document: docs[target.path] != nil
        case .folder: target.path.isEmpty ? !docs.isEmpty : docs.keys.contains { $0.hasPrefix(target.path + "/") }
        }
    }
}

extension View {
    func confirmLeavingArchive(_ target: Binding<ArchiveIntakeTarget?>,
                               change: @escaping (ArchiveIntakeTarget, Bool) -> Void) -> some View {
        confirmationDialog(Text("Leave out of the archive?", tableName: "DocumentArchive"),
                           isPresented: Binding(get: { target.wrappedValue != nil },
                                                set: { if !$0 { target.wrappedValue = nil } }),
                           titleVisibility: .visible, presenting: target.wrappedValue) { pending in
            Button { change(pending, false) } label: { Text("Keep What Is There", tableName: "DocumentArchive") }
            Button(role: .destructive) { change(pending, true) } label: {
                Text("Move It to the Trash", tableName: "DocumentArchive")
            }
            Button(role: .cancel) {} label: { Text("Cancel", tableName: "DocumentArchive") }
        }
    }
}

struct ArchiveIntakeSheet: View {
    let client: APIClient
    let changed: @MainActor () async -> Void

    @Environment(\.dismiss) private var dismiss
    @State private var intake: ArchiveIntake?
    @State private var read = ReadState()
    @State private var expanded: Set<String> = []
    @State private var pending: ArchiveIntakeTarget?
    @State private var saving = false
    @State private var revision = 0
    @State private var problem: String?

    private var waiting: Bool {
        intake?.instances.contains { $0.waiting > 0 } == true
    }

    var body: some View {
        NavigationStack {
            List {
                Text("Every document enters by itself. The files stay where they are.", tableName: "DocumentArchive")
                    .foregroundStyle(Color.textSecondary)
                if intake?.lowSpace == true {
                    Label {
                        Text("Less than 10 GB is free on the server’s disk. New documents wait until there is more room.",
                             tableName: "DocumentArchive")
                    } icon: {
                        Image(systemName: "externaldrive.badge.exclamationmark")
                    }
                }
                LoadWarnings(read.failure, retry: load)
                if let intake {
                    if let sorting = intake.sorting, sorting.waiting > 0 {
                        Section {
                            archiveSortingCount(sorting.waiting).foregroundStyle(Color.textSecondary)
                            ForEach(sorting.held) { held in
                                LabeledContent(held.instance) { Text(held.why) }
                            }
                        }
                    }
                    ForEach(intake.instances) { instance in
                        Section {
                            instanceRow(instance)
                            outRows(instance)
                        }
                    }
                } else if read.isPending(hasRows: false) {
                    ProgressView()
                }
            }
            .disabled(saving)
            .navigationTitle(Text("What Enters the Archive", tableName: "DocumentArchive"))
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button { dismiss() } label: { Text("Done", tableName: "DocumentArchive") }
                        .disabled(saving)
                }
            }
            .confirmLeavingArchive($pending) { change($0, out: true, trash: $1) }
            .alert(Text("Document Archive", tableName: "DocumentArchive"),
                   isPresented: Binding(get: { problem != nil }, set: { if !$0 { problem = nil } })) {
                Button(role: .cancel) {} label: { Text("OK", tableName: "DocumentArchive") }
            } message: { Text(problem ?? "") }
        }
        .sheetFrame(minWidth: 480, minHeight: 420)
        .interactiveDismissDisabled(saving)
        .task { await load() }
        .task(id: waiting && !saving) {
            while waiting && !saving && !Task.isCancelled {
                do { try await Task.sleep(for: .seconds(4)) } catch { break }
                if waiting && !saving { await load() }
            }
        }
    }

    private func instanceRow(_ row: ArchiveIntake.Instance) -> some View {
        VStack(alignment: .leading, spacing: Design.Space.s4) {
            Toggle(isOn: Binding(get: { row.enters }, set: { enters in
                let target = ArchiveIntakeTarget(instance: row.instance, kind: .folder, path: "")
                if enters || row.archived == 0 { change(target, out: !enters) } else { pending = target }
            })) {
                Text(row.instance).font(.headline)
            }
            .accessibilityLabel(Text("Let in documents from \(row.instance)", tableName: "DocumentArchive"))
            .disabled(!read.confirmed)
            Text("\(row.archived) of \(row.documents) in the archive", tableName: "DocumentArchive")
                .font(.footnote)
                .foregroundStyle(Color.textSecondary)
            if row.waiting > 0 {
                ProgressView(value: Double(row.archived), total: Double(row.documents))
                    .progressViewStyle(.linear)
                    .accessibilityHidden(true)
            }
        }
    }

    @ViewBuilder
    private func outRows(_ row: ArchiveIntake.Instance) -> some View {
        let open = expanded.contains(row.id)
        let rules = row.leftOut.filter { !$0.path.isEmpty }
        let paths = Set(row.out.map(\.path))
        let extra = rules.filter { $0.kind == .folder || !paths.contains($0.path) }
        let count = row.out.count
        if count > 0 {
            Button {
                if open { expanded.remove(row.id) } else { expanded.insert(row.id) }
            } label: {
                Label {
                    if count == 1 {
                        Text("1 stays out", tableName: "DocumentArchive")
                    } else {
                        Text("\(count) stay out", tableName: "DocumentArchive")
                    }
                } icon: {
                    Image(systemName: open ? "chevron.down" : "chevron.right")
                }
            }
            .buttonStyle(.plain)
            .accessibilityValue(open ? Text("Expanded", tableName: "DocumentArchive")
                                     : Text("Collapsed", tableName: "DocumentArchive"))
            if open {
                let excluded = Set(rules.filter { $0.kind == .document }.map(\.path))
                ForEach(row.out) { entry in
                    HStack {
                        VStack(alignment: .leading, spacing: Design.Space.s4) {
                            Text(entry.title)
                            Text(entry.path).font(.caption).foregroundStyle(Color.textSecondary)
                            reason(entry)
                                .font(.footnote)
                                .foregroundStyle(Color.textSecondary)
                        }
                        Spacer()
                        if entry.why == .doubt || entry.why == .leftOut || excluded.contains(entry.path) {
                            letIn(row.instance, kind: .document, path: entry.path)
                        }
                    }
                }
            }
        }
        ForEach(extra, id: \.self) { rule in
            HStack {
                VStack(alignment: .leading, spacing: Design.Space.s4) {
                    Label(rule.path, systemImage: rule.kind == .folder ? "folder" : "doc")
                    Text("Left out", tableName: "DocumentArchive")
                        .font(.footnote)
                        .foregroundStyle(Color.textSecondary)
                }
                Spacer()
                letIn(row.instance, kind: rule.kind, path: rule.path)
            }
        }
    }

    private func letIn(_ instance: String, kind: ArchiveIntake.Kind, path: String) -> some View {
        Button {
            change(ArchiveIntakeTarget(instance: instance, kind: kind, path: path), out: false)
        } label: { Text("Let In", tableName: "DocumentArchive") }
        .buttonStyle(.bordered)
        .accessibilityLabel(Text("Let in \(path)", tableName: "DocumentArchive"))
        .disabled(!read.confirmed)
    }

    private func reason(_ entry: ArchiveIntake.Entry) -> Text {
        switch entry.why {
        case .leftOut: Text("Left out", tableName: "DocumentArchive")
        case .deleted: Text("Deleted from the archive", tableName: "DocumentArchive")
        case .trash: Text("In the archive trash", tableName: "DocumentArchive")
        case .name: Text("Its name has symbols such as an apostrophe or brackets, or it is too many folders deep. Once the instance renames or moves it, it enters by itself.",
                         tableName: "DocumentArchive")
        case .big: Text("Too big", tableName: "DocumentArchive")
        case .failed: entry.text.map { Text($0) } ?? Text("Couldn’t add it", tableName: "DocumentArchive")
        case .doubt:
            switch entry.of {
            case .deleted: Text("It may be a document you deleted, under a new name. Let it in?", tableName: "DocumentArchive")
            case .trash: Text("It may be a document in the trash, under a new name. Let it in?", tableName: "DocumentArchive")
            case .moved: Text("It may be a document from a section you chose, moved here. Let it in as a new one?", tableName: "DocumentArchive")
            default: Text("It may be a document you left out, under a new name. Let it in?", tableName: "DocumentArchive")
            }
        case .moved, .unknown: Text("Stays out", tableName: "DocumentArchive")
        }
    }

    private func load() async {
        let started = revision
        do {
            let fresh = try await client.archiveIntake()
            guard !Task.isCancelled, started == revision, !saving else { return }
            intake = fresh
            read.succeed()
        } catch {
            if !Task.isCancelled, started == revision, !saving { read.fail(error) }
        }
    }

    private func change(_ target: ArchiveIntakeTarget, out: Bool, trash: Bool = false) {
        guard !saving, read.confirmed else { return }
        saving = true
        revision += 1
        Task {
            do {
                intake = try await client.leaveOutOfArchive(instance: target.instance, kind: target.kind,
                                                             path: target.path, out: out, trash: trash)
                read.succeed()
                await changed()
                saving = false
            } catch {
                problem = APIError.from(error)?.message
                read.reset()
                saving = false
                await load()
                await changed()
            }
        }
    }
}
