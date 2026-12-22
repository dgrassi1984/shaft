import SHAFTKit
import SwiftUI

/// The group whose context applies to a piece of autonomous work.
struct WorkGroupMenu: View {
    let groups: [WorkGroupRef]
    let current: WorkGroupRef?
    var disabled = false
    let select: (String?) -> Void

    var body: some View {
        if !groups.isEmpty {
            Menu {
                Button { select(nil) } label: {
                    if current == nil { Label("None", systemImage: "checkmark") } else { Text("None") }
                }
                ForEach(groups) { group in
                    Button { select(group.id) } label: {
                        if current?.id == group.id {
                            Label(group.name, systemImage: "checkmark")
                        } else {
                            Text(group.name)
                        }
                    }
                }
            } label: {
                Label("Group", systemImage: "folder")
            }
            .disabled(disabled)
        }
    }
}

extension View {
    /// Expanded rows also offer the group menu on touch screens, where a context menu is less discoverable.
    @MainActor
    func workGroupActions(store: WorkStore, instance: String, work: String,
                          current: WorkGroupRef?, expanded: Bool) -> some View {
        let menu = WorkGroupMenu(groups: store.groups(for: instance), current: current,
                                 disabled: store.changingGroup.contains("\(instance)/\(work)")) { group in
            Task { await store.setGroup(instance: instance, work: work, group: group) }
        }
        return VStack(alignment: .leading, spacing: Design.Space.s4) {
            self
            #if os(iOS)
            if expanded { menu.buttonStyle(.borderless) }
            #endif
        }
        .contextMenu { menu }
    }
}
