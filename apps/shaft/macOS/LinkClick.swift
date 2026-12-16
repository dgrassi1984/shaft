import AppKit
import SHAFTKit

/// A click on a link to a document or an artifact: with Command held it opens in a window of its own (the pop out),
/// without it in the chat's side panel.
enum LinkClick {
    enum Target: Equatable {
        case document(String)
        case artifact(String)
    }

    static func popsOut(_ flags: NSEvent.ModifierFlags) -> Bool {
        flags.contains(.command)
    }

    /// What a target from `ChatLink.document` names: an artifact's folder, else a document's path.
    static func target(_ path: String) -> Target {
        if let slug = ArtifactTarget.slug(of: path) { return .artifact(slug) }
        return .document(path)
    }
}
