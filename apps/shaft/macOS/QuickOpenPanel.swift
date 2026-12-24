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
    @State private var contents: [Entry] = []
    @State private var missing: [String] = []
    @State private var loading = true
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
                (threads?.threads ?? []).map { thread in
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
        if store.reminders?.shown == true { shown.append(.reminders) }
        if contacts.hasConversations { shown.append(.contacts) }
        return shown.compactMap { place in
            guard let id = place.content?.id else { return nil }
            return Entry(item: QuickOpenItem(id: id, kind: .place, title: place.title, detail: "Section", date: nil),
                         choice: .place(place))
        }
    }

    var body: some View {
        let entries = chats + places + contents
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
            if hits.isEmpty {
                Text("No matches.")
                    .foregroundStyle(Color.textSecondary)
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                    .padding(20)
            } else {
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

            if let status {
                Rectangle().fill(Color.hairline).frame(height: 1)
                Text(status)
                    .font(.caption)
                    .foregroundStyle(Color.textSecondary)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.horizontal, 16)
                    .padding(.vertical, 8)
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
        .task { await load() }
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

    private var status: String? {
        let chatsMissing = store.instances.compactMap { row in
            store.threadsError[row.name] == nil ? nil : "Threads for \(row.name)"
        }
        let failures = (missing + chatsMissing).sorted()
        if !failures.isEmpty { return "Could not load: \(failures.joined(separator: ", "))." }
        return loading ? "Loading documents, artifacts and meetings…" : nil
    }

    private enum Listing: Sendable {
        case documents(String, [DocEntry])
        case artifacts(String, [ArtifactEntry])
        case meetings([Meeting])
        case failed(String)
    }

    /// Keep chats available while each independent server list comes back.
    private func load() async {
        let client = store.client
        await withTaskGroup(of: Listing.self) { group in
            for instance in store.instances {
                let name = instance.name
                group.addTask {
                    do { return .documents(name, try await client.docs(name).docs) }
                    catch { return .failed("Documents for \(name)") }
                }
                group.addTask {
                    do { return .artifacts(name, try await client.artifacts(name).artifacts) }
                    catch { return .failed("Artifacts for \(name)") }
                }
            }
            group.addTask {
                do { return .meetings(try await client.meetings()) }
                catch { return .failed("Meetings") }
            }
            for await list in group {
                guard !Task.isCancelled else { return }
                append(list)
            }
        }
        if !Task.isCancelled { loading = false }
    }

    private func append(_ list: Listing) {
        switch list {
        case .documents(let name, let docs):
            contents += docs.map { doc in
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
            contents += artifacts.map { artifact in
                let content = TabPageContent.artifact(instance: name, slug: artifact.slug)
                let item = QuickOpenItem(id: content.id, kind: .artifact, title: artifact.title,
                                         detail: name, date: artifact.mtime)
                return Entry(item: item, choice: .content(content, title: artifact.title))
            }
        case .meetings(let meetings):
            contents += meetings.map { meeting in
                let content = TabPageContent.meeting(id: meeting.id)
                let title = meeting.displayTitle
                let detail = meeting.account ?? "Unfiled"
                let item = QuickOpenItem(id: content.id, kind: .meeting, title: title,
                                         detail: detail, date: meeting.started)
                return Entry(item: item, choice: .content(content, title: title))
            }
        case .failed(let label):
            missing.append(label)
        }
    }
}
