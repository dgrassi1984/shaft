import Foundation
import Synchronization
import Testing
@testable import SHAFTKit

/// The composer's Folder… (+ menu): which shared/<label>/ the message names after the grant.
struct SharedFolderReferenceTests {
    typealias Folder = AccessResponse.SharedFolder

    @Test func aNewFolderIsFoundByItsPath() {
        let after = [Folder(label: "Docs", path: "/Users/o/Docs"), Folder(label: "Docs-2", path: "/Users/o/Work/Docs")]
        #expect(SharedFolderReference.label(for: "/Users/o/Work/Docs", before: [after[0]], after: after) == "Docs-2")
    }

    /// Bug class: the server stores the resolved path (/private/var for /var); matching only the path as picked found
    /// nothing for a folder that was already shared, so the message named no folder.
    @Test func anAlreadySharedFolderIsFoundAsItResolves() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("sfr-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }
        let real = String(cString: realpath(dir.path, nil))
        let held = [Folder(label: dir.lastPathComponent, path: real)]
        #expect(SharedFolderReference.label(for: dir.path + "/", before: held, after: held) == dir.lastPathComponent)
    }

    /// A server path typed on a phone does not resolve here: the one entry the grant added is the one.
    @Test func aServerPathFallsBackToTheOneNewEntry() {
        let before = [Folder(label: "A", path: "/srv/a")]
        let after = before + [Folder(label: "Notes", path: "/Volumes/Data/Notes")]
        #expect(SharedFolderReference.label(for: "~/Notes", before: before, after: after) == "Notes")
    }

    @Test func nothingFoundIsNil() {
        let held = [Folder(label: "A", path: "/srv/a")]
        #expect(SharedFolderReference.label(for: "/srv/b", before: held, after: held) == nil)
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
    nonisolated static func access(_ folders: [(String, String)]) -> String {
        let list = folders.map { #"{"label": "\#($0.0)", "path": "\#($0.1)"}"# }.joined(separator: ", ")
        return """
            {"instance": "wisp", "folders": [\(list)],
             "browser": {"run": false}, "web_search": false, "telegram": false,
             "mail": [], "calendar": [], "drive": [], "chat": [], "google_accounts": []}
            """
    }

    @Test func pickedFoldersAreGrantedAndNamedInTheDraft() async throws {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent("sfc-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: folder) }
        let held = Mutex<[(String, String)]>([("Docs", "/srv/Docs")])
        let server = StubServer { request in
            if request.method == "POST", let path = request.json?["what"] as? String {
                held.withLock { list in
                    if !list.contains(where: { $0.1 == path }) {
                        list.append((URL(fileURLWithPath: path).lastPathComponent + "-2", path))
                    }
                }
            }
            return .json(200, Self.access(held.withLock { $0 }))
        }
        let store = InstancesStore(client: server.client,
                                   outbox: try Outbox(directory: folder.appending(path: "outbox")),
                                   drafts: DraftStore(directory: folder.appending(path: "drafts")))
        let chat = store.chat("wisp", .from)
        chat.draft.text = "Read"

        #expect(await chat.shareFolders(["/srv/Docs", "/srv/new/Docs"]))
        #expect(chat.draft.text == "Read shared/Docs/ shared/Docs-2/ ")
        #expect(chat.actionError == nil)
        let requests = server.requests
        #expect(requests.map { "\($0.method) \($0.path)" } == ["GET /app/v1/access/wisp", "POST /app/v1/access/wisp",
                                                              "POST /app/v1/access/wisp"])
        #expect(requests[2].json as? [String: String] == ["grant": "folder", "action": "grant", "what": "/srv/new/Docs"])
    }

    /// A server before shared folders lists none: nothing is granted, the draft is untouched, the reason shows.
    @Test func anOlderServerSharesNothing() async throws {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent("sfo-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: folder) }
        let server = StubServer { _ in
            .json(200, #"{"instance": "wisp", "folder": null, "browser": {"run": false}, "web_search": false, "telegram": false, "mail": [], "calendar": [], "drive": [], "chat": [], "google_accounts": []}"#)
        }
        let store = InstancesStore(client: server.client,
                                   outbox: try Outbox(directory: folder.appending(path: "outbox")),
                                   drafts: DraftStore(directory: folder.appending(path: "drafts")))
        let chat = store.chat("wisp", .from)
        #expect(await chat.shareFolders(["/srv/Docs"]) == false)
        #expect(chat.draft.text.isEmpty)
        #expect(chat.actionError?.message.contains("cannot share folders") == true)
        #expect(server.requests.map(\.method) == ["GET"])
    }
}
