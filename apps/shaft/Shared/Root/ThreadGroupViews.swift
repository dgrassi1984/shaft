import SHAFTKit
import SwiftUI
import UniformTypeIdentifiers

/// What a view that offers the custom groups' commands (the sidebar, a chat's ⋯) asks and answers with: the name of a
/// new or renamed group, the confirmation before one is deleted, and the server's reason when a change was refused
/// (the group may have been deleted on another device). Each such view has its own, so a refusal shows where the
/// command was given.
@MainActor @Observable
final class ThreadGroupActions {
    enum Naming: Equatable {
        /// A new group, with `thread` in it when it comes from that thread's Move to Group.
        case create(instance: String, thread: String?)
        case rename(instance: String, group: CustomThreadGroup)
    }
    struct Deletion: Equatable {
        var instance: String
        var group: CustomThreadGroup
    }

    var naming: Naming?
    var name = ""
    var deletion: Deletion?
    var refusal: String?
    /// The group whose context is open.
    var context: GroupContextTarget?

    /// A question or an answer of its is over the view (which then is not being read).
    var asking: Bool { naming != nil || deletion != nil || refusal != nil || context != nil }

    func askNew(_ instance: String, thread: String? = nil) {
        name = ""
        naming = .create(instance: instance, thread: thread)
    }

    func askRename(_ instance: String, _ group: CustomThreadGroup) {
        name = group.name
        naming = .rename(instance: instance, group: group)
    }

    func saveName(_ naming: Naming, in store: InstancesStore) {
        let name = name
        run {
            switch naming {
            case .create(let instance, let thread):
                SidebarDisclosure.set(instance, expanded: true)
                return await store.createGroup(instance, title: name, assigning: thread)
            case .rename(let instance, let group):
                return await store.renameGroup(instance, id: group.id, title: name)
            }
        }
    }

    func assign(_ instance: String, thread: String, to group: String?, in store: InstancesStore) {
        run { await store.assignThread(instance, id: thread, group: group) }
    }

    func move(_ instance: String, _ group: CustomThreadGroup, by offset: Int, in store: InstancesStore) {
        run { await store.moveGroup(instance, id: group.id, by: offset) }
    }

    func delete(_ deletion: Deletion, in store: InstancesStore) {
        run { await store.deleteGroup(deletion.instance, id: deletion.group.id) }
    }

    private func run(_ change: @escaping () async -> APIError?) {
        Task { if let refused = await change(), !refused.isUnpaired { refusal = refused.message } }
    }
}

extension View {
    func threadGroupPrompts(_ actions: ThreadGroupActions) -> some View { modifier(ThreadGroupPrompts(actions: actions)) }
}

private struct ThreadGroupPrompts: ViewModifier {
    @Bindable var actions: ThreadGroupActions
    @Environment(InstancesStore.self) private var store

    private var creating: Bool {
        if case .rename = actions.naming { return false }
        return true
    }

    private var deleteTitle: String {
        String(localized: "Delete the group \u{201C}\(actions.deletion?.group.name ?? "")\u{201D}?")
    }

    func body(content: Content) -> some View {
        content
            .sheet(item: $actions.context) { GroupContextSheet(target: $0, client: store.client) }
            .alert(creating ? "New group" : "Rename the group", isPresented: Binding(
                get: { actions.naming != nil }, set: { if !$0 { actions.naming = nil } }
            ), presenting: actions.naming) { naming in
                TextField("Name", text: $actions.name)
                Button(creating ? "Create" : "Rename") { actions.saveName(naming, in: store) }
                    .disabled(actions.name.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                Button("Cancel", role: .cancel) {}
            }
            .confirmationDialog(deleteTitle, isPresented: Binding(
                get: { actions.deletion != nil }, set: { if !$0 { actions.deletion = nil } }
            ), titleVisibility: .visible, presenting: actions.deletion) { deletion in
                Button("Delete Group", role: .destructive) { actions.delete(deletion, in: store) }
                Button("Cancel", role: .cancel) {}
            } message: { _ in
                Text("Its conversations stay available.")
            }
            .alert("Could not change the group", isPresented: Binding(
                get: { actions.refusal != nil }, set: { if !$0 { actions.refusal = nil } }
            )) {
                Button("OK", role: .cancel) {}
            } message: {
                Text(actions.refusal ?? "")
            }
    }
}

/// Move to Group ▸ (the groups, the thread's own ticked; New Group…) and Remove from Group, for a thread's menu. Nothing
/// on a server before groups.
struct MoveToGroupMenu: View {
    let instance: String
    let thread: String
    let actions: ThreadGroupActions
    @Environment(InstancesStore.self) private var store

    @AppStorage(ThreadListStyle.storageKey) private var styleRaw = ThreadListStyle.groups.rawValue

    var body: some View {
        if ThreadListStyle.stored(styleRaw) == .groups, store.supportsGroups(instance), let list = store.threads(instance),
           let row = list.threads.first(where: { $0.id == thread }) {
            let groups = list.groups ?? []
            let current = groups.first { $0.id == row.groupID }
            let busy = store.moving.contains(instance)
            Menu {
                ForEach(groups) { group in
                    Toggle(group.name, isOn: Binding(get: { group == current }, set: { _ in
                        if group != current { actions.assign(instance, thread: thread, to: group.id, in: store) }
                    }))
                }
                if !groups.isEmpty { Divider() }
                Button("New Group…") { actions.askNew(instance, thread: thread) }
            } label: {
                Label("Move to Group", systemImage: "folder")
            }
            .disabled(busy)
            if current != nil {
                Button { actions.assign(instance, thread: thread, to: nil, in: store) } label: {
                    Label("Remove from Group", systemImage: "folder.badge.minus")
                }
                .disabled(busy)
            }
        }
    }
}

/// A custom group's commands: the ⋯ of its header on the Mac, its context menu everywhere.
struct CustomGroupMenu: View {
    let instance: String
    let group: CustomThreadGroup
    let actions: ThreadGroupActions
    @Environment(InstancesStore.self) private var store

    var body: some View {
        let moves = SidebarMoveAvailability(id: group.id, ids: (store.threads(instance)?.groups ?? []).map(\.id))
        Group {
            if group.takesContext {
                Button("Context…") { actions.context = .init(instance: instance, group: group.id) }
            }
            Button("Rename…") { actions.askRename(instance, group) }
            if moves.up { Button("Move Up") { actions.move(instance, group, by: -1, in: store) } }
            if moves.down { Button("Move Down") { actions.move(instance, group, by: 1, in: store) } }
            Divider()
            Button("Delete Group…", role: .destructive) {
                actions.deletion = .init(instance: instance, group: group)
            }
        }
        .disabled(store.moving.contains(instance))
    }
}

#if os(macOS)
/// A thread dragged from its row onto a group's header. Only this app reads it: dropped on a chat or a text field it is
/// nothing.
enum ThreadDrag {
    static let type = UTType(exportedAs: "app.shaft.sidebar-thread")

    static func provider(_ instance: String, _ thread: String) -> NSItemProvider {
        let provider = NSItemProvider()
        let data = Data("\(instance)/\(thread)".utf8)
        provider.registerDataRepresentation(forTypeIdentifier: type.identifier, visibility: .ownProcess) { done in
            done(data, nil)
            return nil
        }
        return provider
    }

    /// The thread of `instance` that `providers` carries; a thread of another instance is not one.
    static func thread(of instance: String, in providers: [NSItemProvider], found: @escaping @MainActor (String) -> Void) -> Bool {
        guard let provider = providers.first(where: { $0.hasItemConformingToTypeIdentifier(type.identifier) }) else {
            return false
        }
        _ = provider.loadDataRepresentation(forTypeIdentifier: type.identifier) { data, _ in
            guard let parts = data.map({ String(decoding: $0, as: UTF8.self).split(separator: "/", maxSplits: 1) }),
                  parts.count == 2, parts[0] == instance else { return }
            let id = String(parts[1])
            Task { @MainActor in found(id) }
        }
        return true
    }
}
#endif
