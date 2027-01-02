import Foundation
import Synchronization
import Testing
@testable import SHAFTKit

/// The composer's Folder… (+ menu): which shared/<label>/ the message names after the grant.
struct SharedFolderReferenceTests {
    typealias Folder = AccessResponse.SharedFolder

    /// Two entries new since the list was last read (another device granted one meanwhile): the path decides.
    @Test func anOlderServersListIsMatchedByPathNeverByWhatIsNew() {
        let after = [Folder(label: "Docs", path: "/Users/o/Docs"), Folder(label: "Other", path: "/Users/o/Other")]
        #expect(SharedFolderReference.label(for: "/Users/o/Docs/", in: after) == "Docs")
        // Bug class: "the one entry new since before" named another device's folder; no match is no label.
        #expect(SharedFolderReference.label(for: "~/Notes", in: after) == nil)
    }

    /// The server stores the resolved path: a folder picked through a symlink is found as it resolves.
    @Test func aFolderPickedThroughASymlinkIsFoundAsItResolves() throws {
        let base = FileManager.default.temporaryDirectory.appendingPathComponent("sfr-\(UUID().uuidString)")
        let real = base.appendingPathComponent("real/Notes")
        try FileManager.default.createDirectory(at: real, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: base) }
        let link = base.appendingPathComponent("link")
        try FileManager.default.createSymbolicLink(at: link, withDestinationURL: real)
        let held = [Folder(label: "Notes", path: String(cString: realpath(real.path, nil)))]
        #expect(held[0].path != link.path)
        #expect(SharedFolderReference.label(for: link.path, in: held) == "Notes")
    }

    @Test func theMentionIsAppendedOnce() {
        #expect(SharedFolderReference.appending("Docs", to: "") == "shared/Docs/ ")
        #expect(SharedFolderReference.appending("Docs", to: "Look at") == "Look at shared/Docs/ ")
        #expect(SharedFolderReference.appending("Docs", to: "Look at\n") == "Look at\nshared/Docs/ ")
        #expect(SharedFolderReference.appending("Docs", to: "in shared/Docs/ please") == "in shared/Docs/ please")
    }
}

/// Folder… end to end against a server stand-in: the grant goes through the Access API, the draft names the folder.
@MainActor
struct ShareFoldersFromComposerTests {
    nonisolated static func access(_ folders: [(String, String)], granted: (String, String)? = nil) -> String {
        let list = folders.map { #"{"label": "\#($0.0)", "path": "\#($0.1)"}"# }.joined(separator: ", ")
        let named = granted.map { #", "granted": {"label": "\#($0.0)", "path": "\#($0.1)"}"# } ?? ""
        return """
            {"instance": "wisp", "folders": [\(list)]\(named),
             "browser": {"run": false}, "web_search": false, "telegram": false,
             "mail": [], "calendar": [], "drive": [], "chat": [], "google_accounts": []}
            """
    }

    /// The chat and its store (the chat holds its store weakly: keep both alive), and the folder to remove.
    func chat(_ server: StubServer) throws -> (ChatStore, InstancesStore, URL) {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent("sfc-\(UUID().uuidString)")
        let store = InstancesStore(client: server.client,
                                   outbox: try Outbox(directory: folder.appending(path: "outbox")),
                                   drafts: DraftStore(directory: folder.appending(path: "drafts")))
        return (store.chat("wisp", .from), store, folder)
    }

    /// The server names what it granted; the app uses that, not a match of its own (Codex review of the first cut:
    /// `~` and symlinks resolve on the server, another device's grant can land between two reads).
    @Test func pickedFoldersAreGrantedAndNamedAsTheServerSays() async throws {
        let held = Mutex<[(String, String)]>([("Docs", "/srv/Docs")])
        let server = StubServer { request in
            let path = request.json?["what"] as? String ?? ""
            let resolved = path.replacingOccurrences(of: "~", with: "/Users/server")
            let entry: (String, String) = held.withLock { list in
                if let found = list.first(where: { $0.1 == resolved }) { return found }
                let new = (URL(fileURLWithPath: resolved).lastPathComponent + "-2", resolved)
                list.append(new)
                list.append(("Elsewhere", "/srv/elsewhere"))   // another device's grant, landing meanwhile
                return new
            }
            return .json(200, Self.access(held.withLock { $0 }, granted: entry))
        }
        let (chat, store, folder) = try chat(server)
        defer { withExtendedLifetime(store) {} }
        defer { try? FileManager.default.removeItem(at: folder) }
        chat.draft.text = "Read"

        #expect(await chat.shareFolders(["/srv/Docs", "~/Docs"]))
        #expect(chat.draft.text == "Read shared/Docs/ shared/Docs-2/ ")
        #expect(chat.actionError == nil)
        #expect(chat.sharingFolders == false)
        let requests = server.requests
        #expect(requests.map { "\($0.method) \($0.path)" } == ["POST /app/v1/access/wisp", "POST /app/v1/access/wisp"])
        #expect(requests[1].json as? [String: String] == ["grant": "folder", "action": "grant", "what": "~/Docs"])
    }

    /// A server before shared folders lists none: the draft is untouched, the reason shows.
    @Test func anOlderServerSharesNothing() async throws {
        let server = StubServer { _ in
            .json(200, #"{"instance": "wisp", "folder": null, "browser": {"run": false}, "web_search": false, "telegram": false, "mail": [], "calendar": [], "drive": [], "chat": [], "google_accounts": []}"#)
        }
        let (chat, store, folder) = try chat(server)
        defer { withExtendedLifetime(store) {} }
        defer { try? FileManager.default.removeItem(at: folder) }
        #expect(await chat.shareFolders(["/srv/Docs"]) == false)
        #expect(chat.draft.text.isEmpty)
        #expect(chat.actionError?.message.contains("cannot share folders") == true)
    }

    /// Picking a listed folder never grants: one stopped from another device since the list was read is not named.
    @Test func aListedFolderIsNamedOnlyWhileStillSharedAndNeverGranted() async throws {
        let held = Mutex<[(String, String)]>([("Docs", "/srv/Docs")])
        let server = StubServer { _ in
            let answer = Self.access(held.withLock { $0 }).replacingOccurrences(
                of: #""path": "/srv/Docs""#, with: #""path": "/srv/Docs", "write": true"#)
            return .json(200, answer)
        }
        let (chat, store, folder) = try chat(server)
        defer { withExtendedLifetime(store) {} }
        defer { try? FileManager.default.removeItem(at: folder) }
        let docs = AccessResponse.SharedFolder(label: "Docs", path: "/srv/Docs", write: false)

        #expect(await chat.mentionSharedFolder(docs))
        #expect(chat.draft.text == "shared/Docs/ ")
        held.withLock { $0 = [] }
        chat.draft.text = ""
        #expect(await chat.mentionSharedFolder(docs) == false)
        #expect(chat.draft.text.isEmpty)
        #expect(chat.actionError?.message.contains("no longer shared") == true)
        #expect(server.requests.allSatisfy { $0.method == "GET" })
    }
}
