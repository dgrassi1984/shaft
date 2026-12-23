import Foundation
import Testing
@testable import SHAFTKit

struct ThumbnailCacheTests {
    private let origin = URL(string: "https://example.test")!

    @Test func hitStaleReplaceSchemeAndServer() async throws {
        let root = try temporaryFolder("thumbnails")
        defer { try? FileManager.default.removeItem(at: root) }
        let cache = ThumbnailCache(root: root, origin: origin)
        let other = ThumbnailCache(root: root, origin: URL(string: "https://elsewhere.test")!)
        let first = Data([1])
        let second = Data([2])
        await cache.store(first, id: "instance/item", version: "one", dark: false)
        let hit = await cache.load(id: "instance/item", version: "one", dark: false)
        #expect(hit?.data == first && hit?.current == true)
        let stale = await cache.load(id: "instance/item", version: "two", dark: false)
        #expect(stale?.data == first && stale?.current == false)
        #expect(await cache.load(id: "instance/item", version: "one", dark: true) == nil)
        #expect(await other.load(id: "instance/item", version: "one", dark: false) == nil)
        await cache.store(second, id: "instance/item", version: "two", dark: false)
        let replaced = await cache.load(id: "instance/item", version: "two", dark: false)
        #expect(replaced?.data == second && replaced?.current == true)
        await cache.store(first, id: "instance/item", version: "one", dark: true)
        await other.store(first, id: "instance/item", version: "one", dark: false)
        await cache.removeAll()
        #expect(await cache.load(id: "instance/item", version: "two", dark: false) == nil)
        #expect(await cache.load(id: "instance/item", version: "one", dark: true) == nil)
        #expect(await other.load(id: "instance/item", version: "one", dark: false)?.data == first)
    }

    @Test func oldRenderRevisionIsStale() async throws {
        let root = try temporaryFolder("thumbnail-revision")
        defer { try? FileManager.default.removeItem(at: root) }
        let cache = ThumbnailCache(root: root, origin: origin)
        let bytes = Data([1, 2, 3])
        await cache.store(bytes, id: "a", version: "v", dark: false)
        let directory = try #require(FileManager.default.contentsOfDirectory(at: root, includingPropertiesForKeys: nil).first)
        let file = try #require(FileManager.default.contentsOfDirectory(at: directory, includingPropertiesForKeys: nil).first)
        var entry = try #require(PropertyListSerialization.propertyList(from: Data(contentsOf: file),
                                                                       format: nil) as? [String: Any])
        entry["revision"] = ThumbnailCache.renderRevision - 1
        try PropertyListSerialization.data(fromPropertyList: entry, format: .binary, options: 0).write(to: file)
        let stale = await cache.load(id: "a", version: "v", dark: false)
        #expect(stale?.data == bytes && stale?.current == false)
    }

    @Test func lruAndCorruptFile() async throws {
        let root = try temporaryFolder("thumbnail-lru")
        defer { try? FileManager.default.removeItem(at: root) }
        let cache = ThumbnailCache(root: root, origin: origin, limit: 2400)
        let bytes = Data(repeating: 7, count: 1000)
        await cache.store(bytes, id: "a", version: "v", dark: false)
        await cache.store(bytes, id: "b", version: "v", dark: false)
        let server = try #require(FileManager.default.contentsOfDirectory(at: root, includingPropertiesForKeys: nil).first)
        let files = try FileManager.default.contentsOfDirectory(at: server, includingPropertiesForKeys: nil)
        #expect(files.count == 2)
        for file in files {
            try FileManager.default.setAttributes([.modificationDate: Date(timeIntervalSince1970: 1)], ofItemAtPath: file.path)
        }
        #expect(await cache.load(id: "a", version: "v", dark: false)?.data == bytes)
        await cache.store(bytes, id: "c", version: "v", dark: false)
        #expect(await cache.load(id: "b", version: "v", dark: false) == nil)
        #expect(await cache.load(id: "a", version: "v", dark: false)?.data == bytes)
        #expect(await cache.load(id: "c", version: "v", dark: false)?.data == bytes)
        for file in try FileManager.default.contentsOfDirectory(at: server, includingPropertiesForKeys: nil) {
            try Data("corrupt".utf8).write(to: file)
        }
        #expect(await cache.load(id: "a", version: "v", dark: false) == nil)
        #expect(await cache.load(id: "c", version: "v", dark: false) == nil)
        #expect(try FileManager.default.contentsOfDirectory(at: server, includingPropertiesForKeys: nil).isEmpty)
    }

    @Test func invalidationPreventsLateWrites() async throws {
        let root = try temporaryFolder("thumbnail-invalidate")
        defer { try? FileManager.default.removeItem(at: root) }
        let cache = ThumbnailCache(root: root, origin: origin)
        await cache.store(Data([1]), id: "a", version: "v", dark: false)
        cache.invalidate()
        await cache.store(Data([2]), id: "a", version: "v", dark: false)
        #expect(await cache.load(id: "a", version: "v", dark: false) == nil)
    }
}
