import AppKit
import SHAFTKit

/// A click on a link to a document or an artifact, as in a browser: it opens in a tab of the main window, with Command
/// held in a tab behind the one shown, with Option held in a window of its own (the pop out).
enum LinkClick: Equatable {
    case tab
    case background
    case window

    static func of(_ flags: NSEvent.ModifierFlags) -> LinkClick {
        if flags.contains(.option) { return .window }
        return flags.contains(.command) ? .background : .tab
    }
}
