import Foundation
import os
import Testing
@testable import SHAFTKit

@MainActor
struct AttachmentZipTests {
    private let title = "tundra 2026-12-30 14.33"
    private let client = APIClient(credential: ServerCredential(
        baseURL: URL(string: "https://example.com")!, device: "test", secret: "test", name: "test", login: "test"
    ))
    private let attachments = [
        SHAFTKit.Attachment(name: "tundra.txt", bytes: 1, image: false, text: true, url: "/file/0"),
        SHAFTKit.Attachment(name: "tundra.csv", bytes: 1, image: false, text: true, url: "/file/1"),
    ]

    @Test func aFinishedJobOffersTheZipForSaving() async throws {
        let archive = archive()
        let zipper = AttachmentZipper { _, _, _, _ in archive }
        let task = try #require(start(zipper))
        await task.value
        #expect(zipper.job == nil)
        #expect(zipper.saver.file?.name == archive.name)
        #expect(zipper.saver.file?.data == archive.data)
        #expect(zipper.saver.problem == nil)
    }

    @Test func missingFilesRequireAcknowledgingAWarningBeforeSaving() async throws {
        let archive = archive(missing: [.init(name: "tundra.csv", message: "Gone.")])
        let zipper = AttachmentZipper { _, _, _, _ in archive }
        let task = try #require(start(zipper))
        await task.value
        let warning = try #require(zipper.saver.problem)
        #expect(warning.contains("The zip contains the other files."))
        #expect(warning.contains("tundra.csv: Gone."))
        #expect(zipper.saver.warningFile?.name == archive.name)
        #expect(zipper.saver.warningFile?.data == archive.data)
        #expect(zipper.saver.file == nil)
    }

    @Test func cancellingClearsTheJobAndDropsItsLateResult() async throws {
        let gate = ArchiveReplyGate()
        let archive = archive()
        let zipper = AttachmentZipper { _, _, _, progress in
            await gate.hold()
            progress(2)
            return archive
        }
        let task = try #require(start(zipper))
        for _ in 0..<400 {
            if await gate.started { break }
            try await Task.sleep(for: .milliseconds(5))
        }
        #expect(await gate.started)
        zipper.cancel()
        #expect(zipper.job == nil)
        #expect(task.isCancelled)
        await gate.release()
        await task.value
        #expect(zipper.job == nil)
        #expect(zipper.saver.file == nil)
        #expect(zipper.saver.problem == nil)
    }

    @Test func aSecondStartIsIgnoredWhileTheFirstJobRuns() async throws {
        let archive = archive()
        let zipper = AttachmentZipper { _, _, _, _ in archive }
        let first = try #require(start(zipper))
        let second = zipper.start(message: "second", attachments: attachments, title: title, client: client)
        #expect(second == nil)
        #expect(zipper.job?.message == "first")
        await first.value
        #expect(zipper.saver.file?.name == archive.name)
    }

    @Test func aHiddenJobOffersTheZipOnceWhenShown() async throws {
        let archive = archive()
        let zipper = AttachmentZipper { _, _, _, _ in archive }
        let task = try #require(start(zipper))
        zipper.hidden = true
        await task.value
        #expect(zipper.job == nil)
        #expect(zipper.saver.file == nil)
        #expect(zipper.saver.problem == nil)
        #expect(zipper.start(message: "second", attachments: attachments, title: title, client: client) == nil)

        zipper.hidden = false
        #expect(zipper.saver.file?.name == archive.name)
        #expect(zipper.saver.file?.data == archive.data)
        zipper.saver.file = nil
        zipper.hidden = true
        zipper.hidden = false
        #expect(zipper.saver.file == nil)
        #expect(zipper.saver.problem == nil)
    }

    @Test func cancellingAWaitingZipReleasesItsBytes() async throws {
        let released = OSAllocatedUnfairLock(initialState: false)
        let name = title + ".zip"
        let zipper = AttachmentZipper { _, _, _, _ in
            let count = 4096
            let bytes = UnsafeMutableRawPointer.allocate(byteCount: count, alignment: 1)
            bytes.initializeMemory(as: UInt8.self, repeating: 0, count: count)
            let data = Data(bytesNoCopy: bytes, count: count, deallocator: .custom { pointer, _ in
                pointer.deallocate()
                released.withLock { $0 = true }
            })
            return .init(data: data, name: name, missing: [])
        }
        zipper.hidden = true
        let task = try #require(start(zipper))
        await task.value
        #expect(zipper.job == nil)
        #expect(!released.withLock { $0 })

        zipper.cancel()
        #expect(released.withLock { $0 })
        zipper.hidden = false
        #expect(zipper.saver.file == nil)
        #expect(zipper.saver.problem == nil)
    }

    @Test func aHiddenJobShowsItsMissingFileWarningWhenShown() async throws {
        let archive = archive(missing: [.init(name: "tundra.csv", message: "Gone.")])
        let zipper = AttachmentZipper { _, _, _, _ in archive }
        zipper.hidden = true
        let task = try #require(start(zipper))
        await task.value
        #expect(zipper.saver.problem == nil)
        #expect(zipper.saver.warningFile == nil)

        zipper.hidden = false
        let warning = try #require(zipper.saver.problem)
        #expect(warning.contains("The zip contains the other files."))
        #expect(warning.contains("tundra.csv: Gone."))
        #expect(zipper.saver.warningFile?.name == archive.name)
        #expect(zipper.saver.warningFile?.data == archive.data)
        #expect(zipper.saver.file == nil)
    }

    @Test func aHiddenJobShowsItsErrorWhenShown() async throws {
        let zipper = AttachmentZipper { _, _, _, _ in
            throw APIError.transport(code: -1, message: "Connection lost.")
        }
        zipper.hidden = true
        let task = try #require(start(zipper))
        await task.value
        #expect(zipper.saver.problem == nil)

        zipper.hidden = false
        #expect(zipper.saver.problem == "Could not download the attachments: Connection lost.")
        #expect(zipper.saver.file == nil)
    }

    @Test func showingTheTabBeforeTheJobFinishesOffersTheZipImmediately() async throws {
        let gate = ArchiveReplyGate()
        let archive = archive()
        let zipper = AttachmentZipper { _, _, _, _ in
            await gate.hold()
            return archive
        }
        let task = try #require(start(zipper))
        for _ in 0..<400 {
            if await gate.started { break }
            try await Task.sleep(for: .milliseconds(5))
        }
        #expect(await gate.started)
        zipper.hidden = true
        zipper.hidden = false
        await gate.release()
        await task.value
        #expect(zipper.saver.file?.name == archive.name)
        #expect(zipper.saver.file?.data == archive.data)
        #expect(zipper.saver.problem == nil)
    }

    private func start(_ zipper: AttachmentZipper) -> Task<Void, Never>? {
        zipper.start(message: "first", attachments: attachments, title: title, client: client)
    }

    private func archive(missing: [AttachmentArchive.Missing] = []) -> AttachmentArchive.Archive {
        .init(data: Data([1, 2, 3]), name: title + ".zip", missing: missing)
    }
}

private actor ArchiveReplyGate {
    private(set) var started = false
    private var released = false
    private var waiting: CheckedContinuation<Void, Never>?

    func hold() async {
        started = true
        if !released { await withCheckedContinuation { waiting = $0 } }
    }

    func release() {
        released = true
        waiting?.resume()
        waiting = nil
    }
}
