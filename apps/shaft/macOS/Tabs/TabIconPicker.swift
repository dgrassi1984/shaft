import AppKit
import SHAFTKit
import SwiftUI

/// Pick an icon and preview its tint without closing the popover between choices.
struct TabIconPicker: View {
    let current: TabIcon?
    let choose: (TabIcon?) -> Void

    @State private var query = ""
    @State private var tint: TabIcon.Tint?
    @FocusState private var focused: Bool

    var body: some View {
        let search = query.trimmingCharacters(in: .whitespacesAndNewlines)
        let groups = TabIcon.groups.map { group in
            (name: group.name, symbols: group.symbols.filter {
                search.isEmpty || $0.label.localizedCaseInsensitiveContains(search)
            })
        }.filter { !$0.symbols.isEmpty }

        VStack(spacing: 0) {
            VStack(spacing: Design.Space.s8) {
                HStack(spacing: Design.Space.s8) {
                    Image(systemName: "magnifyingglass")
                        .foregroundStyle(Color.textSecondary)
                        .accessibilityHidden(true)
                    TextField("Search icons", text: $query)
                        .textFieldStyle(.plain)
                        .foregroundStyle(Color.textPrimary)
                        .focused($focused)
                        .accessibilityLabel("Search icons")
                }
                .padding(Design.Space.s8)
                .background(Color.canvas, in: RoundedRectangle(cornerRadius: Design.Radius.pill))

                HStack(spacing: Design.Space.s4) {
                    tintDot(nil)
                    ForEach(TabIcon.Tint.allCases, id: \.self) { tintDot($0) }
                }
                .accessibilityElement(children: .contain)
                .accessibilityLabel("Icon tint")
            }
            .padding(Design.Space.s12)

            Rectangle().fill(Color.hairline).frame(height: 1)
            if groups.isEmpty {
                Text("No matches.")
                    .foregroundStyle(Color.textSecondary)
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                ScrollView {
                    VStack(alignment: .leading, spacing: Design.Space.s12) {
                        ForEach(groups, id: \.name) { group in
                            VStack(alignment: .leading, spacing: Design.Space.s4) {
                                Text(group.name)
                                    .font(.caption.weight(.medium))
                                    .foregroundStyle(Color.textSecondary)
                                    .accessibilityAddTraits(.isHeader)
                                LazyVGrid(columns: [GridItem(.adaptive(minimum: 32, maximum: 32),
                                                              spacing: Design.Space.s4)],
                                          spacing: Design.Space.s4) {
                                    ForEach(group.symbols, id: \.symbol) { item in
                                        symbolButton(item.symbol, label: item.label)
                                    }
                                }
                            }
                        }
                    }
                    .padding(Design.Space.s12)
                }
                .scrollBounceBehavior(.basedOnSize)
            }
            Rectangle().fill(Color.hairline).frame(height: 1)
            Button("Use Default Icon") { choose(nil) }
                .disabled(current == nil)
                .padding(Design.Space.s12)
        }
        .frame(width: 320, height: 380)
        .background(Color.elevated)
        .onAppear { focused = true }
        .onChange(of: current, initial: true) { tint = current?.tint }
    }

    private func tintDot(_ choice: TabIcon.Tint?) -> some View {
        let selected = tint == choice
        let label = choice?.rawValue.capitalized ?? "No tint"
        return Button {
            tint = choice
            if let current { choose(TabIcon(symbol: current.symbol, tint: choice)) }
        } label: {
            ZStack {
                if let choice {
                    Circle().fill(choice.color).frame(width: 18, height: 18)
                } else {
                    Image(systemName: "nosign")
                        .font(.system(size: 18))
                        .foregroundStyle(Color.textSecondary)
                }
            }
            .frame(width: 28, height: 28)
            .overlay { Circle().strokeBorder(selected ? Color.brand : Color.clear, lineWidth: 2) }
            .contentShape(Circle())
        }
        .buttonStyle(.plain)
        .help(label)
        .accessibilityLabel(label)
        .accessibilityAddTraits(selected ? .isSelected : [])
    }

    private func symbolButton(_ symbol: String, label: String) -> some View {
        let selected = current?.symbol == symbol
        let shape = RoundedRectangle(cornerRadius: Design.Radius.pill)
        return Button {
            choose(TabIcon(symbol: symbol, tint: tint))
        } label: {
            Image(systemName: symbol)
                .font(.system(size: 14))
                .foregroundStyle(tint?.color ?? Color.textPrimary)
                .frame(width: 32, height: 32)
                .background(selected ? Color.rowSelected : Color.clear, in: shape)
                .overlay { shape.strokeBorder(selected ? Color.brand : Color.clear, lineWidth: 1) }
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .help(label)
        .accessibilityLabel(label)
        .accessibilityAddTraits(selected ? .isSelected : [])
    }
}

extension TabIcon.Tint {
    /// Use the system's appearance-aware colors on both light and dark canvases.
    var color: Color {
        switch self {
        case .blue: Color(nsColor: .systemBlue)
        case .green: Color(nsColor: .systemGreen)
        case .orange: Color(nsColor: .systemOrange)
        case .red: Color(nsColor: .systemRed)
        case .purple: Color(nsColor: .systemPurple)
        case .pink: Color(nsColor: .systemPink)
        case .teal: Color(nsColor: .systemTeal)
        case .yellow: Color(nsColor: .systemYellow)
        }
    }
}
