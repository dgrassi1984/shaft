import AppKit
import SHAFTKit
import SwiftUI

enum QuickOpenChoice: Equatable {
    case chat(ChatSelection)
    case content(TabPageContent, title: String)
    case place(SidebarPlace)
}

/// An overlay in the main window, with the same keyboard focus for searching and picking a result.
struct QuickOpenPanel: View {
    let store: InstancesStore
    let recent: [String]
    let open: (QuickOpenChoice, _ background: Bool) -> Void
    let close: () -> Void

    @State private var query = ""
    @State private var selectedID: String?
    @State private var contents: [String: [Entry]] = [:]
    @State private var contentReads: [String: ReadState] = [:]
    @State private var loadGeneration = 0
    @FocusState private var focused: Bool
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(ContactsStore.self) private var contacts

    private struct Entry {
        let item: QuickOpenItem
        let choice: QuickOpenChoice
    }

    private var chats: [Entry] {
        store.instances.flatMap { instance in
            let name = instance.name
            let threads = store.threads(name)
            let main = QuickOpenItem(id: "chat:\(name)/main", kind: .chat, title: name, detail: "Main chat",
                                     date: threads?.from.last ?? instance.last)
            return [Entry(item: main, choice: .chat(ChatSelection(name, store.defaultRef(name))))] +
                (threads?.threads ?? []).filter { !$0.isEmptyCowork }.map { thread in
                    let item = QuickOpenItem(id: "chat:\(name)/\(thread.id)", kind: .chat, title: thread.title,
                                             detail: name, date: thread.updated ?? thread.last ?? thread.created)
                    return Entry(item: item, choice: .chat(ChatSelection(name, .thread(thread.id))))
                }
        }
    }

    /// The sidebar's sections, those it shows now.
    private var places: [Entry] {
        var shown: [SidebarPlace] = [.unread, .work, .calendar, .artifacts, .meetings]
        if (store.approvals?.pending ?? 0) > 0 { shown.append(.approvals) }
        if store.hasArchive { shown.append(.archive) }
        if store.reminders?.shown == true { shown.append(.reminders) }
        if contacts.hasConversations { shown.append(.contacts) }
        return shown.compactMap { place in
            guard let id = place.content?.id else { return nil }
            return Entry(item: QuickOpenItem(id: id, kind: .place, title: place.title, detail: "Section", date: nil),
                         choice: .place(place))
        }
    }

    var body: some View {
        let entries = chats + places + sourceLabels.flatMap { contents[$0] ?? [] }
        let state = readState
        let hits = QuickOpen.matches(query, in: entries.map(\.item), recent: recent)
        let selected = hits.first { $0.id == selectedID } ?? hits.first
        let shape = RoundedRectangle(cornerRadius: Design.Radius.bubble, style: .continuous)
        VStack(spacing: 0) {
            HStack(spacing: 10) {
                Image(systemName: "magnifyingglass")
                    .foregroundStyle(Color.textSecondary)
                    .accessibilityHidden(true)
                TextField("Open Quickly", text: $query)
                    .textFieldStyle(.plain)
                    .font(.title3)
                    .foregroundStyle(Color.textPrimary)
                    .focused($focused)
                    .accessibilityLabel("Open Quickly")
                    .onKeyPress(.upArrow, phases: [.down, .repeat]) { _ in
                        move(-1, in: hits, from: selected)
                        return .handled
                    }
                    .onKeyPress(.downArrow, phases: [.down, .repeat]) { _ in
                        move(1, in: hits, from: selected)
                        return .handled
                    }
                    .onKeyPress(.return, phases: .down) { press in
                        if let selected {
                            choose(selected, from: entries, background: press.modifiers.contains(.command))
                        }
                        return .handled
                    }
                    .onKeyPress(.escape) {
                        close()
                        return .handled
                    }
                    .onChange(of: query) { selectedID = nil }
            }
            .padding(16)

            Rectangle().fill(Color.hairline).frame(height: 1)
            if state.isEmpty(hasRows: !hits.isEmpty) {
                Text("No matches.")
                    .foregroundStyle(Color.textSecondary)
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                    .padding(20)
            } else if !hits.isEmpty {
                ScrollViewReader { reader in
                    ScrollView {
                        LazyVStack(spacing: 2) {
                            ForEach(hits) { item in
                                row(item, selected: item.id == selected?.id) {
                                    let flags = NSApp.currentEvent?.modifierFlags ?? NSEvent.modifierFlags
                                    choose(item, from: entries, background: flags.contains(.command))
                                }
                                .id(item.id)
                            }
                        }
                        .padding(8)
                    }
                    .onChange(of: selected?.id, initial: true) {
                        if let id = selected?.id {
                            withAnimation(reduceMotion ? nil : Design.Motion.spring) { reader.scrollTo(id) }
                        }
                    }
                    .onChange(of: hits.map(\.id)) {
                        if let id = selected?.id { reader.scrollTo(id) }
                    }
                }
            }

            if state.failure != nil {
                LoadWarnings(state.failure) { await load(retry: true) }
                    .padding(16)
            } else if state.isPending(hasRows: !hits.isEmpty) {
                LoadPending("Searching…")
            } else if state.isUpdating(hasRows: !hits.isEmpty) {
                LoadUpdating().padding(8)
            }
        }
        .frame(width: 560)
        .frame(maxHeight: 420)
        .background(Color.elevated, in: shape)
        .clipShape(shape)
        .overlay { shape.strokeBorder(Color.hairline, lineWidth: 1) }
        .shadow(color: .black.opacity(0.18), radius: 20, y: 8)
        .uxScreen("quick_open")
        .onAppear {
            UXLog.shared.record(.notice, "window", ["kind": .word("quick_open")])
            focused = true
        }
        .task(id: instanceNames) { await load() }
    }

    private func row(_ item: QuickOpenItem, selected: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack(spacing: 10) {
                Image(systemName: symbol(item.kind))
                    .foregroundStyle(selected ? Color.brand : Color.textSecondary)
                    .frame(width: 24)
                VStack(alignment: .leading, spacing: 2) {
                    Text(item.title)
                        .font(.body.weight(.medium))
                        .foregroundStyle(Color.textPrimary)
                        .lineLimit(1)
                    Text(item.detail)
                        .font(.caption)
                        .foregroundStyle(Color.textSecondary)
                        .lineLimit(1)
                }
                Spacer(minLength: 0)
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 6)
            .background(selected ? Color.rowSelected : Color.clear,
                        in: RoundedRectangle(cornerRadius: Design.Radius.pill))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .focusable(false)
        .accessibilityLabel("\(item.kind.rawValue.capitalized), \(item.title), \(item.detail)")
        .accessibilityAddTraits(selected ? .isSelected : [])
    }

    private func symbol(_ kind: QuickOpenItem.Kind) -> String {
        switch kind {
        case .chat: "bubble.left"
        case .document: "doc.text"
        case .artifact: "rectangle.on.rectangle"
        case .meeting: "waveform"
        case .place: "sidebar.left"
        }
    }

    private func move(_ by: Int, in hits: [QuickOpenItem], from selected: QuickOpenItem?) {
        guard let selected, let index = hits.firstIndex(of: selected) else { return }
        selectedID = hits[min(max(index + by, 0), hits.count - 1)].id
    }

    private func choose(_ item: QuickOpenItem, from entries: [Entry], background: Bool) {
        guard let entry = entries.first(where: { $0.item.id == item.id }) else { return }
        open(entry.choice, background)
        close()
    }

    private var instanceNames: [String] { store.instances.map(\.name).sorted() }

    private var sourceLabels: [String] {
        ["Meetings"] + instanceNames.flatMap { ["Documents for \($0)", "Artifacts for \($0)"] }
    }

    private var readState: ReadState {
        var contactsRead = ReadState()
        if contacts.response != nil { contactsRead.succeed() }
        if let message = contacts.loadError { contactsRead.fail(message) }
        return ReadState.all([store.listRead, contactsRead]
                             + instanceNames.filter { store.threadsState($0) != .unsupported }
                                 .map { store.threadsRead[$0] ?? ReadState() }
                             + sourceLabels.map { contentReads[$0] ?? ReadState() })
    }

    private enum Listing: Sendable {
        case documents(String, [DocEntry])
        case artifacts(String, [ArtifactEntry])
        case meetings([Meeting])
        case failed(String, String)
        case cancelled
    }

    /// Keep chats and completed lists available while the remaining sources answer.
    private func load(retry: Bool = false) async {
        loadGeneration += 1
        let generation = loadGeneration
        if !retry {
            let current = Set(sourceLabels)
            contents = contents.filter { current.contains($0.key) }
            contentReads = contentReads.filter { current.contains($0.key) }
        }
        let client = store.client
        async let sidebar: Void = refreshSidebar(retry: retry)
        await withTaskGroup(of: Listing.self) { group in
            for name in instanceNames {
                group.addTask {
                    do { return .documents(name, try await client.docs(name).docs) }
                    catch {
                        guard let message = APIError.from(error)?.message else { return .cancelled }
                        return .failed("Documents for \(name)", message)
                    }
                }
                group.addTask {
                    do { return .artifacts(name, try await client.artifacts(name).artifacts) }
                    catch {
                        guard let message = APIError.from(error)?.message else { return .cancelled }
                        return .failed("Artifacts for \(name)", message)
                    }
                }
            }
            group.addTask {
                do { return .meetings(try await client.meetings()) }
                catch {
                    guard let message = APIError.from(error)?.message else { return .cancelled }
                    return .failed("Meetings", message)
                }
            }
            for await list in group {
                guard !Task.isCancelled, generation == loadGeneration else { return }
                apply(list)
            }
        }
        await sidebar
    }

    private func refreshSidebar(retry: Bool) async {
        if retry || contacts.response == nil { await contacts.refresh() }
        guard retry || !store.listRead.answered else { return }       // the sidebar keeps its own lists current
        await store.refresh()
        await store.refreshMovedThreads(all: retry)
    }

    private func apply(_ list: Listing) {
        switch list {
        case .documents(let name, let docs):
            let label = "Documents for \(name)"
            contentReads[label, default: ReadState()].succeed()
            contents[label] = docs.map { doc in
                let content = TabPageContent.document(instance: name, path: doc.path)
                let path = doc.path as NSString
                let title = doc.title
                let folder = path.deletingLastPathComponent
                let detail = title != path.lastPathComponent ? "\(name) / \(doc.path)"
                    : folder.isEmpty ? name : "\(name) / \(folder)"
                let item = QuickOpenItem(id: content.id, kind: .document, title: title, detail: detail, date: doc.mtime)
                return Entry(item: item, choice: .content(content, title: title))
            }
        case .artifacts(let name, let artifacts):
            let label = "Artifacts for \(name)"
            contentReads[label, default: ReadState()].succeed()
            contents[label] = artifacts.map { artifact in
                let content = TabPageContent.artifact(instance: name, slug: artifact.slug)
                let item = QuickOpenItem(id: content.id, kind: .artifact, title: artifact.title,
                                         detail: name, date: artifact.mtime)
                return Entry(item: item, choice: .content(content, title: artifact.title))
            }
        case .meetings(let meetings):
            contentReads["Meetings", default: ReadState()].succeed()
            contents["Meetings"] = meetings.map { meeting in
                let content = TabPageContent.meeting(id: meeting.id)
                let title = meeting.displayTitle
                let detail = meeting.account ?? "Unfiled"
                let item = QuickOpenItem(id: content.id, kind: .meeting, title: title,
                                         detail: detail, date: meeting.started)
                return Entry(item: item, choice: .content(content, title: title))
            }
        case .failed(let label, let message):
            contentReads[label, default: ReadState()].fail("\(label): \(message)")
        case .cancelled:
            break
        }
    }
}
