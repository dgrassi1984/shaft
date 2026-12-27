import Testing

@MainActor
struct PageFindTests {
    @Test func nilSearchAnswerClearsTheCurrentCount() async throws {
        let engine = TestFindEngine()
        engine.answer = FindState(count: 2, index: 0)
        let find = openFind(with: engine)
        try await waitUntil { find.hasCurrentCount }

        engine.answer = nil
        find.search(now: true)
        try await waitUntil { find.failed }
        #expect(!find.hasCurrentCount)
        #expect(find.count == 0)
        #expect(find.index == -1)
    }

    @Test func nilStepAnswerClearsTheCurrentCount() async throws {
        let engine = TestFindEngine()
        engine.answer = FindState(count: 2, index: 0)
        let find = openFind(with: engine)
        try await waitUntil { find.hasCurrentCount }

        find.next()
        try await waitUntil { find.failed }
        #expect(!find.hasCurrentCount)
        #expect(find.count == 0)
        #expect(find.index == -1)
    }

    @Test func retryClearsFailureAndSetsTheCount() async throws {
        let engine = TestFindEngine()
        let find = openFind(with: engine)
        try await waitUntil { find.failed }

        engine.answer = FindState(count: 3, index: 1)
        find.search(now: true)
        #expect(!find.failed)
        try await waitUntil { find.hasCurrentCount }
        #expect(!find.failed)
        #expect(find.count == 3)
        #expect(find.index == 1)
    }

    @Test func changingTheQueryClearsFailure() async throws {
        let find = openFind(with: TestFindEngine())
        try await waitUntil { find.failed }

        find.query = "another"
        #expect(!find.failed)
        #expect(!find.hasCurrentCount)
    }

    @Test func anEngineReplacedDuringSearchIsSearchedAgain() async throws {
        let engine = TestFindEngine()
        let replacement = TestFindEngine()
        replacement.answer = FindState(count: 2, index: 1)
        let find = openFind(with: engine)
        engine.onSearch = { [weak find] in find?.engine = replacement }

        try await waitUntil { find.hasCurrentCount }
        #expect(replacement.queries == ["word"])
        #expect(!find.failed)
        #expect(find.count == 2)
        #expect(find.index == 1)
    }

    private func openFind(with engine: TestFindEngine) -> PageFind {
        let find = PageFind()
        find.engine = engine
        find.query = "word"
        find.open()
        return find
    }

    private func waitUntil(_ condition: () -> Bool, at source: SourceLocation = #_sourceLocation) async throws {
        let deadline = ContinuousClock.now + .seconds(5)
        while !condition(), ContinuousClock.now < deadline {
            await Task.yield()
        }
        try #require(condition(), sourceLocation: source)
    }
}

@MainActor
private final class TestFindEngine: FindEngine {
    let available = true
    var answer: FindState?
    var onSearch: (() -> Void)?
    private(set) var queries: [String] = []

    func search(_ query: String) async -> FindState? {
        queries.append(query)
        onSearch?()
        return answer
    }

    func step(forward: Bool) async -> FindState? { nil }
    func clear() {}
    func shown(_ shown: Bool) {}
    func focusContent() {}
}
