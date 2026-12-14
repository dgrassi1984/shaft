import SHAFTKit
import SwiftUI
#if os(macOS)
import AppKit
#else
import UIKit
#endif

// MARK: - Colours

/// The chart's model colours, by slot (UsageDashboard.slots), and Other: a validated categorical palette with its own
/// steps for the dark surface. Text never wears them; a swatch beside the name carries the identity.
enum UsageColors {
    static let slots: [Color] = [
        dynamic(0x257DE0, 0x338CED), dynamic(0xF47230, 0xE76624), dynamic(0x00B894, 0x00A888), dynamic(0xF2A600, 0xD28E05),
    ]
    static let other = dynamic(0x9A9A93, 0x6B6B66)

    static func color(_ slot: Int?) -> Color { slot.map { slots[$0] } ?? other }

    static func color(for source: UsageSource) -> Color {
        switch source {
        case .conversation: .brand
        case .autonomous: .codeString
        case .unattributed: other
        }
    }

    static func level(_ level: UsageLevel) -> Color {
        switch level {
        case .normal: .accentColor
        case .warning: .warning
        case .critical: .danger
        case .stale: .textTertiary
        }
    }

    private static func dynamic(_ light: UInt32, _ dark: UInt32) -> Color {
        func rgb(_ v: UInt32) -> (CGFloat, CGFloat, CGFloat) {
            (CGFloat(v >> 16 & 0xFF) / 255, CGFloat(v >> 8 & 0xFF) / 255, CGFloat(v & 0xFF) / 255)
        }
        #if os(macOS)
        return Color(nsColor: NSColor(name: nil) { appearance in
            let (r, g, b) = rgb(appearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua ? dark : light)
            return NSColor(srgbRed: r, green: g, blue: b, alpha: 1)
        })
        #else
        return Color(uiColor: UIColor { traits in
            let (r, g, b) = rgb(traits.userInterfaceStyle == .dark ? dark : light)
            return UIColor(red: r, green: g, blue: b, alpha: 1)
        })
        #endif
    }
}
