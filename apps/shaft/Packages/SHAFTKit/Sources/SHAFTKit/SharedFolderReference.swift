import Foundation

/// A folder shared from the composer's + menu (Folder…): the label the server gave it, and the mention the draft gets.
/// The instance reads a shared folder as `shared/<label>/` (Settings → Access → Shared folders), so that is what the
/// message names.
public enum SharedFolderReference {
    /// The label of the folder a grant of `path` made, for a server that does not name it (`granted`, older servers):
    /// the one entry whose path is `path` as given, without a trailing /, or as it resolves on this machine (the server
    /// stores the resolved path, e.g. /private/var for /var). Nil unless exactly one entry matches: never a guess from
    /// what else the list holds, which another device's grant may have grown meanwhile.
    public static func label(for path: String, in folders: [AccessResponse.SharedFolder]) -> String? {
        let wanted = forms(of: path)
        let held = folders.filter { wanted.contains($0.path) }
        return held.count == 1 ? held[0].label : nil
    }

    /// What the message says for a folder: its path as the instance sees it.
    public static func mention(_ label: String) -> String { "shared/\(label)/" }

    /// `text` with the folder mentioned at its end, set off by a space; unchanged when it already mentions it.
    public static func appending(_ label: String, to text: String) -> String {
        let mention = mention(label)
        if text.contains(mention) { return text }
        if text.isEmpty || text.last?.isWhitespace == true { return text + mention + " " }
        return text + " " + mention + " "
    }

    private static func forms(of path: String) -> Set<String> {
        var forms: Set<String> = [path]
        if path.count > 1, path.hasSuffix("/") { forms.insert(String(path.dropLast())) }
        if let real = realpath(path, nil) {
            forms.insert(String(cString: real))
            free(real)
        }
        return forms
    }
}
