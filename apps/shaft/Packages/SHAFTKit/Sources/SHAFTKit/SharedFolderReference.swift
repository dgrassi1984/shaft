import Foundation

/// A folder shared from the composer's + menu (Folder…): the label the server gave it, and the mention the draft gets.
/// The instance reads a shared folder as `shared/<label>/` (Settings → Access → Shared folders), so that is what the
/// message names.
public enum SharedFolderReference {
    /// The label the server gave `path` in `after`: the entry whose path is `path` as given or as it resolves on this
    /// machine (the server stores the resolved path, e.g. /private/var for /var), else the one entry new since `before`.
    /// Nil when neither finds it: the grant went through but the app cannot tell which entry it made.
    public static func label(for path: String, before: [AccessResponse.SharedFolder],
                             after: [AccessResponse.SharedFolder]) -> String? {
        let wanted = forms(of: path)
        if let held = after.first(where: { wanted.contains($0.path) }) { return held.label }
        let old = Set(before.map(\.label))
        let new = after.filter { !old.contains($0.label) }
        return new.count == 1 ? new[0].label : nil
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
        let given = (path as NSString).expandingTildeInPath
        var forms: Set<String> = [path, given]
        if given.count > 1, given.hasSuffix("/") { forms.insert(String(given.dropLast())) }
        if let real = realpath(given, nil) {
            forms.insert(String(cString: real))
            free(real)
        }
        return forms
    }
}
