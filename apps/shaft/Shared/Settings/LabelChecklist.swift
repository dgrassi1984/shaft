import SwiftUI

/// A list of mail labels to tick, folded under one row: a mailbox can hold hundreds of labels, so the row says
/// which are chosen and the list opens only to change them. Open at first while none is chosen, so a fresh
/// "Chosen labels" shows something to pick; a filter field narrows a long list.
struct LabelChecklist: View {
    let title: LocalizedStringKey
    let labels: [String]
    let chosen: [String]
    let set: (String, Bool) -> Void

    @State private var expanded: Bool
    @State private var filter = ""

    /// Past this many labels the list gets a filter field.
    nonisolated static let filterThreshold = 8

    init(title: LocalizedStringKey, labels: [String], chosen: [String], set: @escaping (String, Bool) -> Void) {
        self.title = title
        self.labels = labels
        self.chosen = chosen
        self.set = set
        _expanded = State(initialValue: chosen.isEmpty)
    }

    /// "None chosen", "Work", "Work, Family and 3 more": what the folded row says.
    nonisolated static func summary(chosen: [String], shown: Int = 2) -> String {
        if chosen.isEmpty { return String(localized: "None chosen") }
        let head = chosen.prefix(shown).joined(separator: ", ")
        let rest = chosen.count - shown
        return rest > 0 ? String(localized: "\(head) and \(rest) more") : head
    }

    /// The labels whose name holds the filter, ignoring case and accents; all of them for an empty filter.
    nonisolated static func matching(_ labels: [String], filter: String) -> [String] {
        let needle = filter.trimmingCharacters(in: .whitespaces)
        guard !needle.isEmpty else { return labels }
        return labels.filter { $0.range(of: needle, options: [.caseInsensitive, .diacriticInsensitive]) != nil }
    }

    var body: some View {
        DisclosureGroup(isExpanded: $expanded.uxDisclosure()) {
            if labels.count > Self.filterThreshold {
                TextField("Filter labels", text: $filter)
                    .textFieldStyle(.roundedBorder)
                    .autocorrectionDisabled()
                    #if os(iOS)
                    .textInputAutocapitalization(.never)
                    #endif
            }
            let shown = Self.matching(labels, filter: filter)
            ForEach(shown, id: \.self) { label in
                Toggle(label, isOn: Binding(get: { chosen.contains(label) }, set: { set(label, $0) }))
            }
            if shown.isEmpty, !labels.isEmpty {
                Text("No label matches.").font(.footnote).foregroundStyle(.secondary)
            }
        } label: {
            VStack(alignment: .leading, spacing: 2) {
                Text(title)
                Text(Self.summary(chosen: chosen))
                    .font(.caption)
                    .foregroundStyle(Color.textSecondary)
                    .lineLimit(2)
            }
            .accessibilityElement(children: .combine)
        }
    }
}
