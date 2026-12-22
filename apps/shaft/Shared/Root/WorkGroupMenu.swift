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
