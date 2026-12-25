import SHAFTKit
import SwiftUI
#if os(iOS)
import UIKit
#endif

/// Settings → Appearance: this device's own look, kept apart from the server's settings so it works before pairing.
/// A preview at the top draws a short exchange with the choices below it; each choice applies at once, everywhere.
struct AppearancePane: View {
    @AppStorage(AppTheme.storageKey) private var rawTheme = AppTheme.system.rawValue
    @AppStorage(ChatTextSize.storageKey) private var rawSize = ChatTextSize.system.rawValue
    @AppStorage(ReadingFont.storageKey) private var rawFont = ReadingFont.standard.rawValue
    @AppStorage(ReadingWidth.storageKey) private var rawWidth = ReadingWidth.standard.rawValue
    @AppStorage(MessageSpacing.storageKey) private var rawSpacing = MessageSpacing.standard.rawValue
    @AppStorage(SidebarSections.storageKey) private var rawHidden = ""
    @AppStorage(ThreadListStyle.storageKey) private var rawListStyle = ThreadListStyle.groups.rawValue
    @AppStorage(SidebarCowork.storageKey) private var coworkToday = false

    /// An iPhone's column is the screen, never as wide as even Narrow.
    private var showsWidth: Bool {
        #if os(iOS)
        UIDevice.current.userInterfaceIdiom != .phone
        #else
        true
        #endif
    }

    private var isDefault: Bool {
        AppTheme.stored(rawTheme) == .system && ChatTextSize.stored(rawSize) == .system
            && ReadingFont.stored(rawFont) == .standard && ReadingWidth.stored(rawWidth) == .standard
            && MessageSpacing.stored(rawSpacing) == .standard && SidebarSections.hidden(rawHidden).isEmpty
            && ThreadListStyle.stored(rawListStyle) == .groups && !coworkToday
    }

    var body: some View {
        Group {
            Section {
                AppearancePreview(showsWidth: showsWidth)
            }
            .listRowBackground(Color.elevated)

            Section {
                ThemePicker(selection: Binding(get: { AppTheme.stored(rawTheme) }, set: { rawTheme = $0.rawValue }))
            } header: {
                Text("Theme")
            }
            .listRowBackground(Color.elevated)

            Section {
                Picker("Text size", selection: Binding(get: { ChatTextSize.stored(rawSize) },
                                                       set: { rawSize = $0.rawValue })) {
                    ForEach(ChatTextSize.allCases, id: \.self) { Text($0.title).tag($0) }
                }
                segmented("Typeface", ReadingFont.allCases, Binding(get: { ReadingFont.stored(rawFont) },
                                                                     set: { rawFont = $0.rawValue }), title: \.title)
                if showsWidth {
                    segmented("Reading width", ReadingWidth.allCases,
                              Binding(get: { ReadingWidth.stored(rawWidth) }, set: { rawWidth = $0.rawValue }),
                              title: \.title)
                }
                segmented("Message spacing", MessageSpacing.allCases,
                          Binding(get: { MessageSpacing.stored(rawSpacing) }, set: { rawSpacing = $0.rawValue }),
                          title: \.title)
            } header: {
                Text("Chat and documents")
            } footer: {
                Text(showsWidth
                     ? "Text size and typeface apply to messages and documents; code and tables keep their own type. Text size also scales artifact pages. Reading width also sets the composer's."
                     : "Text size and typeface apply to messages and documents; code and tables keep their own type. Text size also scales artifact pages.")
                    .foregroundStyle(Color.textSecondary)
            }
            .listRowBackground(Color.elevated)

            Section {
                segmented("Thread list", ThreadListStyle.allCases,
                          Binding(get: { ThreadListStyle.stored(rawListStyle) }, set: { rawListStyle = $0.rawValue }),
                          title: \.title)
                if ThreadListStyle.stored(rawListStyle) == .groups {
                    ForEach(ThreadKind.allCases, id: \.self) { kind in
                        Toggle(SidebarSections.title(kind), isOn: Binding(
                            get: { !SidebarSections.hidden(rawHidden).contains(kind) },
                            set: { rawHidden = SidebarSections.setting(kind, shown: $0, in: rawHidden) }
                        ))
                    }
                }
                Toggle(SidebarCowork.title, isOn: $coworkToday)
            } header: {
                Text("Sidebar sections")
            } footer: {
                VStack(alignment: .leading) {
                    Text(ThreadListStyle.stored(rawListStyle) == .latest
                         ? "Pinned threads come first, followed by all other threads by latest message. Switching back to Groups keeps any hand order."
                         : "Threads of a section you turn off are listed together under Other threads, or only in the group you put them in.")
                    Text(SidebarCowork.detail)
                }
                .foregroundStyle(Color.textSecondary)
            }
            .listRowBackground(Color.elevated)

            if !isDefault {
                Section {
                    Button("Restore defaults") {
                        rawTheme = AppTheme.system.rawValue
                        rawSize = ChatTextSize.system.rawValue
                        rawFont = ReadingFont.standard.rawValue
                        rawWidth = ReadingWidth.standard.rawValue
                        rawSpacing = MessageSpacing.standard.rawValue
                        rawHidden = ""
                        rawListStyle = ThreadListStyle.groups.rawValue
                        coworkToday = false
                    }
                    .foregroundStyle(Color.brand)
                    .rowTextButton()
                }
                .listRowBackground(Color.elevated)
            }
        }
        .settingsForm()
    }

    @ViewBuilder
    private func segmented<Value: Hashable>(_ label: LocalizedStringKey, _ values: [Value], _ selection: Binding<Value>,
                                            title: KeyPath<Value, LocalizedStringKey>) -> some View {
        // A segmented control draws no label of its own on iOS: the label goes above it there, and beside it on the Mac.
        #if os(iOS)
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            Text(label)
            Picker(label, selection: selection) {
                ForEach(values, id: \.self) { Text($0[keyPath: title]).tag($0) }
            }
            .pickerStyle(.segmented)
            .labelsHidden()
        }
        .padding(.vertical, Design.Space.s4)
        #else
        Picker(label, selection: selection) {
            ForEach(values, id: \.self) { Text($0[keyPath: title]).tag($0) }
        }
        .pickerStyle(.segmented)
        #endif
    }
}

private extension ThreadListStyle {
    var title: LocalizedStringKey {
        switch self {
        case .groups: "Groups"
        case .latest: "Latest message"
        }
    }
}

/// System, Light and Dark as three small windows, the chosen one ringed in the accent.
private struct ThemePicker: View {
    @Binding var selection: AppTheme

    var body: some View {
        HStack(spacing: Design.Space.s16) {
            ForEach(AppTheme.allCases, id: \.self) { theme in
                Button { selection = theme } label: {
                    VStack(spacing: Design.Space.s8) {
                        ThemeThumbnail(theme: theme)
                            .overlay {
                                RoundedRectangle(cornerRadius: Design.Radius.card, style: .continuous)
                                    .strokeBorder(selection == theme ? Color.brand : Color.hairline,
                                                  lineWidth: selection == theme ? 2.5 : 1)
                            }
                        Text(theme.title)
                            .font(.callout.weight(selection == theme ? .semibold : .regular))
                            .foregroundStyle(selection == theme ? Color.textPrimary : Color.textSecondary)
                    }
                    .frame(maxWidth: .infinity)
                    .contentShape(.rect)
                }
                .buttonStyle(.plain)
                .accessibilityLabel(Text(theme.title))
                .accessibilityAddTraits(selection == theme ? [.isButton, .isSelected] : .isButton)
            }
        }
        .padding(.vertical, Design.Space.s8)
    }
}

/// A window drawn in a theme: a sidebar, a heading line and two lines of text. System is split light | dark.
private struct ThemeThumbnail: View {
    let theme: AppTheme

    var body: some View {
        Group {
            switch theme {
            case .light: window(.light)
            case .dark: window(.dark)
            case .system:
                HStack(spacing: 0) {
                    window(.light).frame(width: 46, alignment: .leading).clipped()
                    window(.dark).frame(width: 46, alignment: .trailing).clipped()
                }
            }
        }
        .frame(width: 92, height: 60)
        .clipShape(RoundedRectangle(cornerRadius: Design.Radius.card, style: .continuous))
    }

    private func window(_ scheme: ColorScheme) -> some View {
        HStack(spacing: 0) {
            Color.elevated.frame(width: 24)
            VStack(alignment: .leading, spacing: 5) {
                Capsule().fill(Color.brand).frame(width: 30, height: 5)
                Capsule().fill(Color.textSecondary.opacity(0.6)).frame(width: 46, height: 4)
                Capsule().fill(Color.textSecondary.opacity(0.6)).frame(width: 38, height: 4)
                Spacer(minLength: 0)
                Capsule().fill(Color.operatorChip).frame(width: 34, height: 8).frame(maxWidth: .infinity, alignment: .trailing)
            }
            .padding(7)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(Color.canvas)
        }
        .frame(width: 92, height: 60)
        .environment(\.colorScheme, scheme)
    }
}

/// A question and the start of an answer, drawn with the reading choices: the text size, the typeface, the space
/// between the two turns and (where it applies) the column's width in a window about as wide as a Mac's chat.
private struct AppearancePreview: View {
    let showsWidth: Bool
    private var style = ReadingStyle()
    @State private var available: CGFloat = 0

    init(showsWidth: Bool) { self.showsWidth = showsWidth }

    /// A chat area this wide holds the Wide column with room to spare; the preview shows the column's share of it.
    private static let chatArea: CGFloat = 900

    private var columnWidth: CGFloat? {
        guard showsWidth, available > 0 else { return nil }
        return (available - 2 * Design.Space.s16) * style.measure / Self.chatArea
    }

    private var bodyFont: Font {
        #if os(macOS)
        .system(size: NSFont.preferredFont(forTextStyle: .body).pointSize * style.size.scale)
        #else
        .body
        #endif
    }

    private func heading(_ scale: CGFloat) -> Font {
        #if os(macOS)
        .system(size: (NSFont.preferredFont(forTextStyle: .body).pointSize * style.size.scale * scale).rounded(),
                weight: .bold)
        #else
        Design.Text.heading(1)
        #endif
    }

    var body: some View {
        VStack(alignment: .leading, spacing: style.spacing.turn) {
            HStack {
                Spacer(minLength: Design.Space.s24)
                Text("What changed this week?")
                    .font(bodyFont)
                    .foregroundStyle(Color.textPrimary)
                    .operatorChip()
            }
            VStack(alignment: .leading, spacing: Design.Text.paragraphSpacing) {
                Text("This week").font(heading(1.25)).foregroundStyle(Color.textPrimary)
                Text("Three reviews landed and the release went out on Tuesday. The backlog is down to four items, two of them waiting on you.")
                    .font(bodyFont)
                    .lineSpacing(Design.Text.lineSpacing)
                    .foregroundStyle(Color.textPrimary)
                    .fixedSize(horizontal: false, vertical: true)
                Text("shaft deploy --check")
                    .font(Design.Text.code)
                    .foregroundStyle(Color.textPrimary)
                    .padding(Design.Space.s8)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .elevatedBlock()
            }
        }
        .fontDesign(style.font.design)
        .readingTextSize()
        .frame(maxWidth: columnWidth ?? .infinity, alignment: .leading)
        .frame(maxWidth: .infinity)
        .padding(Design.Space.s16)
        .background(Color.canvas, in: RoundedRectangle(cornerRadius: Design.Radius.card, style: .continuous))
        .padding(.vertical, Design.Space.s4)
        .onGeometryChange(for: CGFloat.self) { $0.size.width } action: { available = $0 }
        .animation(Design.Motion.spring, value: style.measure)
        .animation(Design.Motion.spring, value: style.spacing.turn)
        .accessibilityElement(children: .combine)
        .accessibilityLabel("Preview of a message and its answer")
    }
}
