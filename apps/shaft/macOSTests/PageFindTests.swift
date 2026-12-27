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

    @Test func anOldStepCannotClearTheCountAfterReopening() async throws {
        let engine = TestFindEngine()
        engine.answer = FindState(count: 2, index: 0)
        let find = openFind(with: engine)
        try await waitUntil { find.hasCurrentCount }

        let step = HeldFindAnswer()
        defer { step.release(nil) }
        engine.heldStep = step
        find.next()
        try await waitUntil { step.waiting }

        find.close()
        engine.answer = FindState(count: 4, index: 0)
        find.open()
        try await waitUntil { find.hasCurrentCount }
        step.release(nil)
        try await waitUntil { step.delivered }
        #expect(find.hasCurrentCount)
        #expect(!find.failed)
        #expect(find.count == 4)
    }

    @Test func anOldSearchCannotReplaceTheCountFromChangedContent() async throws {
        let engine = TestFindEngine()
        engine.answer = FindState(count: 3, index: 0)
        let find = openFind(with: engine)
        try await waitUntil { find.hasCurrentCount }

        let search = HeldFindAnswer()
        defer { search.release(nil) }
        engine.heldSearch = search
        find.search(now: true)
        try await waitUntil { search.waiting }
        #expect(!find.hasCurrentCount)

        engine.answer = FindState(count: 4, index: 1)
        find.contentChanged()
        try await waitUntil { find.hasCurrentCount && find.count == 4 }
        search.release(FindState(count: 2, index: 0))
        try await waitUntil { search.delivered }
        #expect(find.count == 4)
        #expect(find.index == 1)
    }

    @Test func changedContentMakesTheCountPendingUntilTheSearchAnswers() async throws {
        let engine = TestFindEngine()
        engine.answer = FindState(count: 2, index: 0)
        let find = openFind(with: engine)
        try await waitUntil { find.hasCurrentCount }

        let search = HeldFindAnswer()
        defer { search.release(nil) }
        engine.heldSearch = search
        find.contentChanged()
        try await waitUntil { search.waiting }
        #expect(!find.hasCurrentCount)
        search.release(FindState(count: 3, index: 0))
        try await waitUntil { search.delivered }
        #expect(find.hasCurrentCount)
        #expect(find.count == 3)
    }

    @Test func anEngineReplacedAfterSearchIsShownAndSearched() async throws {
        let engine = TestFindEngine()
        engine.answer = FindState(count: 2, index: 0)
        let find = openFind(with: engine)
        try await waitUntil { find.hasCurrentCount }

        let replacement = TestFindEngine()
        replacement.answer = FindState(count: 4, index: 0)
        find.engine = replacement
        #expect(replacement.visibility == [true])
        try await waitUntil { find.count == 4 }
        #expect(replacement.queries == ["word"])
        #expect(find.hasCurrentCount)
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
    var heldSearch: HeldFindAnswer?
    var heldStep: HeldFindAnswer?
    private(set) var queries: [String] = []
    private(set) var visibility: [Bool] = []

    func search(_ query: String) async -> FindState? {
        queries.append(query)
        onSearch?()
        if let heldSearch {
            self.heldSearch = nil
            return await heldSearch.receive()
        }
        return answer
    }

    func step(forward: Bool) async -> FindState? {
        guard let heldStep else { return nil }
        self.heldStep = nil
        return await heldStep.receive()
    }
    func clear() {}
    func shown(_ shown: Bool) { visibility.append(shown) }
    func focusContent() {}
}

@MainActor
private final class HeldFindAnswer {
    private var continuation: CheckedContinuation<FindState?, Never>?
    private var released: FindState??
    var waiting: Bool { continuation != nil }
    private(set) var delivered = false

    func receive() async -> FindState? {
        let answer: FindState? = await withCheckedContinuation { continuation in
            if let released { continuation.resume(returning: released) }
            else { self.continuation = continuation }
        }
        // The finder applies the answer on this actor before the next task can run.
        Task { delivered = true }
        return answer
    }

    func release(_ answer: FindState?) {
        guard released == nil else { return }
        released = .some(answer)
        continuation?.resume(returning: answer)
        continuation = nil
    }
}
