import SwiftUI

/// The asset catalog's colors, for the apps and the widgets.
extension Color {
    static let canvas = Color("canvas")
    static let elevated = Color("elevated")
    static let hairline = Color("hairline")
    static let operatorChip = Color("operator")
    static let textPrimary = Color("textPrimary")
    static let textSecondary = Color("textSecondary")
    static let textTertiary = Color("textTertiary")
    static let brand = Color("accent")
    static let onAccent = Color("onAccent")
    static let warning = Color("warning")
    static let danger = Color("danger")
    static let codeKeyword = Color("codeKeyword")
    static let codeString = Color("codeString")
    static let codeComment = Color("codeComment")
    static let codeNumber = Color("codeNumber")
    /// A commented passage in a document: `accent` at low strength, behind `textPrimary` (spec §5).
    static let passage = Color("accent").opacity(0.18)
    /// The selected row of a chat list: a quiet lift over `elevated`, never the system's accent. `textPrimary` and
    /// `textSecondary` keep their full contrast on it (pinned by the contrast test); unread stays the accent dot.
    static let rowSelected = Color("hairline")
}
