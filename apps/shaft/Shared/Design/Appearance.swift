import SwiftUI

/// Device-local choices. Store raw strings so an unknown value can fall back to System.
enum AppTheme: String, CaseIterable {
    case system, light, dark

    static let storageKey = "appearance.theme"
    static func stored(_ raw: String) -> Self { Self(rawValue: raw) ?? .system }

    var colorScheme: ColorScheme? {
        switch self {
        case .system: nil
        case .light: .light
        case .dark: .dark
        }
    }

    var title: LocalizedStringKey {
        switch self {
        case .system: "System"
        case .light: "Light"
        case .dark: "Dark"
        }
    }
}

enum ChatTextSize: String, CaseIterable {
    case system, small, large, extraLarge, huge

    static let storageKey = "appearance.textSize"
    static func stored(_ raw: String) -> Self { Self(rawValue: raw) ?? .system }

    var scale: CGFloat {
        switch self {
        case .system: 1
        case .small: 0.9
        case .large: 1.12
        case .extraLarge: 1.25
        case .huge: 1.4
        }
    }

    var title: LocalizedStringKey {
        switch self {
        case .system: "System"
        case .small: "Small"
        case .large: "Large"
        case .extraLarge: "Extra large"
        case .huge: "Huge"
        }
    }

    #if os(iOS)
    var dynamicTypeSize: DynamicTypeSize? {
        switch self {
        case .system: nil
        case .small: .small
        case .large: .xLarge
        case .extraLarge: .xxLarge
        case .huge: .xxxLarge
        }
    }

    /// The size body text is drawn at over its standard size, as `readingTextSize` picks it.
    func readingScale(inherited: DynamicTypeSize) -> CGFloat {
        let size = inherited.isAccessibilitySize ? inherited : dynamicTypeSize ?? inherited
        let traits = UITraitCollection(preferredContentSizeCategory: UIContentSizeCategory(size))
        return UIFont.preferredFont(forTextStyle: .body, compatibleWith: traits).pointSize / 17
    }
    #endif
}

extension View {
    /// Applied only to reading content. System leaves inherited accessibility sizes intact. The typeface is the text's
    /// own (MarkdownText, OperatorTextView, the Mac's MessageTextView), so times and cards around it keep the system's.
    func readingTextSize() -> some View { modifier(ReadingTextSize()) }
}

private struct ReadingTextSize: ViewModifier {
    @Environment(\.dynamicTypeSize) private var inheritedSize
    private var style = ReadingStyle()

    @ViewBuilder func body(content: Content) -> some View {
        #if os(iOS)
        if !inheritedSize.isAccessibilitySize, let size = style.size.dynamicTypeSize {
            content.dynamicTypeSize(size)
        } else {
            content
        }
        #else
        content
        #endif
    }
}

/// The typeface of what is read: messages and documents (never the composer, code or tables).
enum ReadingFont: String, CaseIterable {
    case standard, serif, rounded

    static let storageKey = "appearance.font"
    static func stored(_ raw: String) -> Self { Self(rawValue: raw) ?? .standard }

    var design: Font.Design {
        switch self {
        case .standard: .default
        case .serif: .serif
        case .rounded: .rounded
        }
    }

    var title: LocalizedStringKey {
        switch self {
        case .standard: "Default"
        case .serif: "Serif"
        case .rounded: "Rounded"
        }
    }
}

#if os(macOS)
extension Font.Design {
    /// The AppKit text's typeface (MarkdownAttributed): the same choice as SwiftUI's.
    var systemDesign: NSFontDescriptor.SystemDesign {
        switch self {
        case .serif: .serif
        case .rounded: .rounded
        case .monospaced: .monospaced
        default: .default
        }
    }
}
#endif

/// How wide the reading column may grow: the feed, the composer under it, and documents (spec §5's measure is Standard).
enum ReadingWidth: String, CaseIterable {
    case narrow, standard, wide

    static let storageKey = "appearance.width"
    static func stored(_ raw: String) -> Self { Self(rawValue: raw) ?? .standard }

    var measure: CGFloat {
        switch self {
        case .narrow: 540
        case .standard: Design.measure
        case .wide: 780
        }
    }

    var title: LocalizedStringKey {
        switch self {
        case .narrow: "Narrow"
        case .standard: "Standard"
        case .wide: "Wide"
        }
    }
}

/// The space between one turn of the conversation and the next (`Design.Space.turn` is Standard).
enum MessageSpacing: String, CaseIterable {
    case compact, standard, roomy

    static let storageKey = "appearance.spacing"
    static func stored(_ raw: String) -> Self { Self(rawValue: raw) ?? .standard }

    var turn: CGFloat {
        switch self {
        case .compact: 12
        case .standard: Design.Space.turn
        case .roomy: 28
        }
    }

    var title: LocalizedStringKey {
        switch self {
        case .compact: "Compact"
        case .standard: "Standard"
        case .roomy: "Roomy"
        }
    }
}

/// The reading choices as a view reads them: each view that draws reading content holds one, so a change in Settings
/// redraws it in every window.
struct ReadingStyle: DynamicProperty {
    @AppStorage(ChatTextSize.storageKey) private var rawSize = ChatTextSize.system.rawValue
    @AppStorage(ReadingFont.storageKey) private var rawFont = ReadingFont.standard.rawValue
    @AppStorage(ReadingWidth.storageKey) private var rawWidth = ReadingWidth.standard.rawValue
    @AppStorage(MessageSpacing.storageKey) private var rawSpacing = MessageSpacing.standard.rawValue

    var size: ChatTextSize { ChatTextSize.stored(rawSize) }
    var font: ReadingFont { ReadingFont.stored(rawFont) }
    var width: ReadingWidth { ReadingWidth.stored(rawWidth) }
    var spacing: MessageSpacing { MessageSpacing.stored(rawSpacing) }
    var measure: CGFloat { width.measure }
}
