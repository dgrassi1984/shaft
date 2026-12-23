import Testing

struct ThumbnailContentTests {
    @Test func documentCut() {
        #expect(ThumbnailContent.document("---\ntitle: Example\n---\nFirst\nSecond", limit: 9) == "First")
        #expect(ThumbnailContent.document("Short") == "Short")
        #expect(ThumbnailContent.document("Unbroken", limit: 4) == "Unbr")
        #expect(ThumbnailContent.document("First\r\nSecond", limit: 8) == "First")
    }

    @MainActor @Test func stateRequestsOnlyRead() async throws {
        for op in ["get", "set", "remove"] {
            let request = ArtifactStateRequest(op: op, key: "key", json: "42")
            let answer = try await ThumbnailContent.state(request) { "{\"key\":1}" }
            #expect(answer == "{\"key\":1}")
        }
    }
}
