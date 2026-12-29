import Foundation
import Testing
@testable import SHAFTKit

@MainActor
struct CoworkUnsentTests {
    #if os(macOS)
    @Test func manualDraftExpiryWaitsDuringInterruption() {
        var draft = CoworkManualDraft()
        draft.append("remember these words", at: 10)
        draft.resume(after: 120)
        draft.expire(at: 189)
        #expect(draft.text == "remember these words")
        draft.expire(at: 190)
        #expect(draft.text.isEmpty)
    }
    #endif

    @Test func corruptFileIsPreservedAndLaterRequestsAreSaved() throws {
        let folder = FileManager.default.temporaryDirectory.appending(path: UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: folder) }
        let manager = FileManager.default
        try manager.createDirectory(at: folder, withIntermediateDirectories: true)
        let file = folder.appending(path: "unsent.json")
        let bytes = Data("invalid JSON".utf8)
        try #require(manager.createFile(atPath: file.path, contents: bytes, attributes: [.posixPermissions: 0o600]))
        let store = CoworkUnsent(file: file)
        #expect(store.items.isEmpty)
        #expect(store.storageError)
        #expect(!store.needsFlushRetry)
        store.flush()
        #expect(store.storageError)
        #expect(!manager.fileExists(atPath: file.path))
        let backups = try manager.contentsOfDirectory(at: folder, includingPropertiesForKeys: nil)
        let backup = try #require(backups.first)
        #expect(backups.count == 1)
        #expect(try Data(contentsOf: backup) == bytes)
        let attrs = try manager.attributesOfItem(atPath: backup.path)
        #expect((attrs[.posixPermissions] as? NSNumber)?.intValue == 0o600)

        let credential = ServerCredential(baseURL: URL(string: "https://example.test")!,
                                          device: "d-1", secret: "s", name: "mac", login: "local")
        let item = CoworkUnsent.Item(text: "later words", instance: "example", language: .en, credential: credential)
        store.put(item, immediately: true)
        #expect(!store.storageError)
        #expect(CoworkUnsent(file: file).items == [item])
        #expect(try Data(contentsOf: backup) == bytes)
    }

    @Test func unreadableFileIsLeftInPlace() throws {
        let file = FileManager.default.temporaryDirectory.appending(path: UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: file) }
        try FileManager.default.createDirectory(at: file, withIntermediateDirectories: true)
        let store = CoworkUnsent(file: file)
        #expect(store.storageError)
        let credential = ServerCredential(baseURL: URL(string: "https://example.test")!,
                                          device: "d-1", secret: "s", name: "mac", login: "local")
        store.put(CoworkUnsent.Item(text: "later words", instance: "example", language: .en, credential: credential),
                  immediately: true)
        #expect(store.storageError)
        #expect(try file.resourceValues(forKeys: [.isDirectoryKey]).isDirectory == true)
        #expect(!store.needsFlushRetry)
    }

    @Test func corruptFileThatCannotBeMovedIsNeverOverwritten() throws {
        let folder = FileManager.default.temporaryDirectory.appending(path: UUID().uuidString)
        let manager = FileManager.default
        defer { try? manager.removeItem(at: folder) }
        try manager.createDirectory(at: folder, withIntermediateDirectories: true)
        let file = folder.appending(path: "unsent.json")
        let bytes = Data("invalid JSON".utf8)
        try #require(manager.createFile(atPath: file.path, contents: bytes, attributes: [.posixPermissions: 0o600]))
        try manager.setAttributes([.posixPermissions: 0o500], ofItemAtPath: folder.path)
        defer { try? manager.setAttributes([.posixPermissions: 0o700], ofItemAtPath: folder.path) }
        let store = CoworkUnsent(file: file)
        #expect(store.storageError)
        try manager.setAttributes([.posixPermissions: 0o700], ofItemAtPath: folder.path)
        let credential = ServerCredential(baseURL: URL(string: "https://example.test")!,
                                          device: "d-1", secret: "s", name: "mac", login: "local")
        store.put(CoworkUnsent.Item(text: "later words", instance: "example", language: .en, credential: credential),
                  immediately: true)
        #expect(store.storageError)
        #expect(try Data(contentsOf: file) == bytes)
    }

    @Test func roundTripThrottlePermissionsAndPairing() async throws {
        let folder = FileManager.default.temporaryDirectory.appending(path: UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: folder) }
        let file = folder.appending(path: "unsent.json")
        let credential = ServerCredential(baseURL: URL(string: "https://example.test")!,
                                          device: "d-1", secret: "s", name: "mac", login: "local")
        let store = CoworkUnsent(file: file)
        var item = CoworkUnsent.Item(text: "first words", instance: "example", language: .en, credential: credential)
        // No disk read between the two: the second must fall within a second of the first write, which is checked below.
        store.put(item)
        item.text = "last words"
        store.put(item)
        #expect(CoworkUnsent(file: file).items.first?.text == "first words")
        let last = item
        #expect(await eventually { CoworkUnsent(file: file).items == [last] })
        let attrs = try FileManager.default.attributesOfItem(atPath: file.path)
        #expect((attrs[.posixPermissions] as? NSNumber)?.intValue == 0o600)
        var other = credential
        other.baseURL = URL(string: "https://other.example.test")!
        #expect(!item.matches(other))
        other = credential
        other.device = "d-2"
        #expect(!item.matches(other))
        #expect(item.matches(credential))
        store.remove(item.id)
        #expect(CoworkUnsent(file: file).items.isEmpty)
    }
}
