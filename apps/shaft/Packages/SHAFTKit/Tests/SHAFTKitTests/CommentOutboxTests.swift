import Testing
@testable import SHAFTKit

@MainActor
struct CommentOutboxTests {
    private let item = OutgoingComment(pid: "post-id", kind: .newThread(anchor: nil, target: "notes/example.md"),
                                       text: "Draft comment", send: .now)

    @Test func composerCanCloseWhileCommentWriteIsPending() async {
        let outbox = CommentOutbox()
        let gate = AsyncStream<Void>.makeStream()
        outbox.submit(item) {
            for await _ in gate.stream { break }
            return (true, nil)
        }

        #expect(outbox.items == [item])
        #expect(outbox.items.first?.state == .sending)

        gate.continuation.finish()
        await waitUntil { outbox.items.isEmpty }
        #expect(outbox.items.isEmpty)
    }

    @Test func successRemovesItem() async {
        let outbox = CommentOutbox()
        outbox.submit(item) { (true, nil) }

        await waitUntil { outbox.items.isEmpty }
        #expect(outbox.items.isEmpty)
    }

    @Test func failureKeepsMessageAndDraftText() async {
        let outbox = CommentOutbox()
        outbox.submit(item) { (false, "Server unavailable") }

        await waitUntil { outbox.items.first?.state == .failed("Server unavailable") }
        #expect(outbox.items.first?.state == .failed("Server unavailable"))
        #expect(outbox.items.first?.text == item.text)
    }

    @Test func retryUsesSamePostIDAndRemovesItemOnSuccess() async {
        let outbox = CommentOutbox()
        var attemptedPIDs: [String?] = []
        outbox.submit(item) {
            attemptedPIDs.append(outbox.items.first?.pid)
            return (attemptedPIDs.count == 2, nil)
        }

        await waitUntil { outbox.items.first?.state == .failed("Not sent") }
        #expect(outbox.items.first?.state == .failed("Not sent"))
        outbox.retry(item.pid)
        #expect(outbox.items.first?.state == .sending)

        await waitUntil { outbox.items.isEmpty }
        #expect(attemptedPIDs == [item.pid, item.pid])
        #expect(outbox.items.isEmpty)
    }

    @Test func discardRemovesFailedItem() async {
        let outbox = CommentOutbox()
        outbox.submit(item) { (false, nil) }

        await waitUntil { outbox.items.first?.state == .failed("Not sent") }
        #expect(outbox.items.first?.state == .failed("Not sent"))
        outbox.discard(item.pid)
        #expect(outbox.items.isEmpty)
    }

    /// A pop out's (or a Mac document window's) own store used to have its own outbox: closing it dropped a failed
    /// comment's text. Every store of one instance and kind now shows the same one.
    @Test func popOutStoresShareThePanelsOutbox() {
        let server = StubServer { _ in .json(404, #"{"error":"not_found","message":"x"}"#) }
        let panel = DocumentsStore(client: server.client, instance: "wisp-outbox")
        #expect(panel.sibling().outbox === panel.outbox)
        #expect(DocumentsStore(client: server.client, instance: "wisp-outbox").outbox === panel.outbox)
        let artifacts = ArtifactsStore(client: server.client, instance: "wisp-outbox")
        #expect(ArtifactsStore(client: server.client, instance: "wisp-outbox").outbox === artifacts.outbox)
        #expect(artifacts.outbox !== panel.outbox)
        #expect(DocumentsStore(client: server.client, instance: "other-outbox").outbox !== panel.outbox)
    }

    private func waitUntil(_ condition: () -> Bool) async {
        let deadline = ContinuousClock.now + .seconds(2)
        while !condition() && ContinuousClock.now < deadline {
            try? await Task.sleep(for: .milliseconds(5))
        }
    }
}
