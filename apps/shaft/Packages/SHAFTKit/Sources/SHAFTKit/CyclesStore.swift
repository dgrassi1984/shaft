import Foundation
import Observation

/// The plan, day pages and selected cycle (§16).
@MainActor
@Observable
public final class CyclesStore {
    public let instance: String
    public private(set) var plan: CyclePlan?
    public private(set) var days: [CycleDay] = []
    public private(set) var next: String?
    public private(set) var open: CycleDetail?
    public private(set) var loading = false
    /// The day list is being fetched (the plan may still be loading after it): what the panel's spinner waits on.
    public private(set) var pageLoading = false
    /// A day page has arrived at least once (an empty one included).
    public private(set) var pageLoaded = false
    public private(set) var error: APIError?
    public private(set) var detailLoading = false
    public private(set) var detailError: APIError?
    public private(set) var ratingError: APIError?
    /// What the server said of the last feedback action, until shown.
    public private(set) var ratingSaid: String?
    public private(set) var filter = ""
    public private(set) var judgeError = ""

    private struct FeedbackDraft {
        var text: String
        var mid: String?
    }

    private var feedbackDrafts: [String: FeedbackDraft] = [:]
    private var sendingFeedback: Set<String> = []

    @ObservationIgnored private let client: APIClient
    @ObservationIgnored private var planETag: String?
    @ObservationIgnored private var pageETag: String?
    @ObservationIgnored private var generation = 0
    @ObservationIgnored private var detailGeneration = 0
    private var cachedDetail = false
    @ObservationIgnored private var earlierLoading = false
    private var ratingWrites: Set<String> = []
    @ObservationIgnored private var ratingRevision = 0
    @ObservationIgnored private var savedRatings: [String: (revision: Int, rating: Rating?)] = [:]

    public init(client: APIClient, instance: String) {
        self.client = client
        self.instance = instance
    }

    /// The plan and the first day page load side by side, and each shows as soon as it arrives: the day list never
    /// waits for the slower plan (it used to, behind a spinner).
    public func refresh() async {
        generation += 1
        let requestedGeneration = generation
        let requestedFilter = filter
        let requestedRatingRevision = ratingRevision
        loading = true
        defer { if generation == requestedGeneration { loading = false } }
        let outcomes = await withTaskGroup(of: (any Error)?.self) { group in
            group.addTask { await self.loadPlan(generation: requestedGeneration) }
            group.addTask {
                await self.loadPage(generation: requestedGeneration, filter: requestedFilter,
                                    ratingRevision: requestedRatingRevision)
            }
            var errors: [(any Error)?] = []
            for await outcome in group { errors.append(outcome) }
            return errors
        }
        guard generation == requestedGeneration else { return }
        if let failure = outcomes.compactMap({ $0 }).first, let apiError = APIError.from(failure) {
            error = apiError
        } else if outcomes.allSatisfy({ $0 == nil }) {
            error = nil
        }
    }

    private func loadPlan(generation requestedGeneration: Int) async -> (any Error)? {
        do {
            await client.restoreCached("/app/v1/plan/\(instance)", as: CyclePlan.self,
                                       if: { plan == nil && generation == requestedGeneration }) { value, tag in
                plan = value
                planETag = tag
            }
            guard generation == requestedGeneration, !Task.isCancelled else { return nil }
            let result = try await client.plan(instance, etag: planETag)
            guard generation == requestedGeneration else { return nil }
            if case .value(let value, let etag) = result {
                plan = value
                planETag = etag
            }
            return nil
        } catch { return error }
    }

    private func loadPage(generation requestedGeneration: Int, filter requestedFilter: String,
                          ratingRevision requestedRatingRevision: Int) async -> (any Error)? {
        pageLoading = true
        defer { if generation == requestedGeneration { pageLoading = false } }
        do {
            let query = [URLQueryItem(name: "filter", value: requestedFilter)]
            await client.restoreCached("/app/v1/cycles/\(instance)", query: query, as: CycleDaysResponse.self,
                                       if: { !pageLoaded && generation == requestedGeneration && ratingRevision == requestedRatingRevision }) { value, tag in
                judgeError = value.judgeError
                days = keepingNewerRatings(in: value.days, since: 0)
                next = value.next
                pageETag = savedRatings.isEmpty ? tag : nil
                pageLoaded = true
            }
            guard generation == requestedGeneration, !Task.isCancelled else { return nil }
            let result = try await client.cycles(instance, filter: requestedFilter, etag: pageETag)
            guard generation == requestedGeneration else { return nil }
            if case .value(let value, let etag) = result {
                judgeError = value.judgeError
                days = keepingNewerRatings(in: value.days, since: requestedRatingRevision)
                next = value.next
                pageETag = ratingRevision == requestedRatingRevision ? etag : nil
            }
            pageLoaded = true
            return nil
        } catch { return error }
    }

    public func loadEarlier() async {
        guard !earlierLoading, !loading, let next else { return }
        earlierLoading = true
        defer { earlierLoading = false }
        let requestedGeneration = generation
        let requestedFilter = filter
        let requestedRatingRevision = ratingRevision
        await run(generation: requestedGeneration) { [self] in
            if case .value(let value, _) = try await client.cycles(instance, before: next, filter: requestedFilter) {
                guard generation == requestedGeneration else { return }
                judgeError = value.judgeError
                days.append(contentsOf: keepingNewerRatings(in: value.days, since: requestedRatingRevision))
                self.next = value.next
            }
        }
    }

    public func setFilter(_ value: String) async {
        generation += 1
        loading = true
        filter = value
        days = []
        pageLoaded = false
        next = nil
        pageETag = nil
        await refresh()
    }

    public func load(_ ts: String) async {
        detailGeneration += 1
        let requestedGeneration = detailGeneration
        let requestedRatingRevision = ratingRevision
        detailLoading = true
        defer { if detailGeneration == requestedGeneration { detailLoading = false } }
        await client.restoreCached("/app/v1/cycles/\(instance)/\(ts)", as: CycleDetail.self,
                                   if: { open?.id != ts && detailGeneration == requestedGeneration && ratingRevision == requestedRatingRevision }) { value, _ in
            var detail = value
            if let saved = savedRatings[ts] { detail.rating = saved.rating }
            open = detail
            cachedDetail = true
            detailError = nil
        }
        guard detailGeneration == requestedGeneration, !Task.isCancelled else { return }
        do {
            var detail = try await client.cycle(instance, ts: ts)
            guard detailGeneration == requestedGeneration else { return }
            if let saved = savedRatings[ts], saved.revision > requestedRatingRevision {
                detail.rating = saved.rating
            }
            open = detail
            cachedDetail = false
            detailError = nil
        } catch {
            guard detailGeneration == requestedGeneration, let apiError = APIError.from(error) else { return }
            if open?.id == ts, let saved = savedRatings[ts], saved.revision > requestedRatingRevision { return }
            if open?.id == ts, !cachedDetail { open = nil }   // a kept store must not show the last copy over the failure
            detailError = apiError
        }
    }

    public func feedbackText(for page: String) -> String { feedbackDrafts[page]?.text ?? "" }

    public func feedbackInFlight(_ page: String) -> Bool { sendingFeedback.contains(page) }

    public func setFeedbackText(_ text: String, for page: String) {
        guard !sendingFeedback.contains(page) else { return }
        let draft = feedbackDrafts[page]
        // Changed words are a new message: under the id of a send whose answer was lost they would be dropped.
        let same = draft.map { Self.answer($0.text) == Self.answer(text) } ?? false
        feedbackDrafts[page] = FeedbackDraft(text: text, mid: same ? draft?.mid : nil)
    }

    private static func answer(_ text: String) -> String { text.trimmingCharacters(in: .whitespacesAndNewlines) }

    public func sendFeedback(page: String, quote: String, cid: String?) async {
        guard !sendingFeedback.contains(page), var draft = feedbackDrafts[page] else { return }
        let answer = Self.answer(draft.text)
        guard !answer.isEmpty else { return }
        let mid = draft.mid ?? OutgoingMessage.newMid()
        draft.mid = mid
        feedbackDrafts[page] = draft
        sendingFeedback.insert(page)
        defer { sendingFeedback.remove(page) }
        do {
            let message = OutgoingMessage(mid: mid, text: "", mode: .background,
                                          quotes: [Quote(quote: quote, answer: answer)], cid: cid)
            let response = try await client.send(instance, message)
            feedbackDrafts[page] = nil
            (ratingError, ratingSaid) = (nil, response.said)
        } catch {
            if let error = APIError.from(error) { (ratingError, ratingSaid) = (error, nil) }
        }
    }

    public func dismissRatingStatus() { (ratingError, ratingSaid) = (nil, nil) }

    public func ratingInFlight(_ ts: String) -> Bool { ratingWrites.contains(ts) }

    @discardableResult
    public func rate(ts: String, thumb: String, reason: String? = nil) async -> String? {
        await feedback(.rateCycle(ts: ts, thumb: thumb, reason: reason), ts: ts)
    }

    public func clearRating(_ id: String, ts: String) async {
        await feedback(FeedbackRequest(op: "clear", id: id), ts: ts)
    }

    @discardableResult
    public func sendRating(_ id: String, ts: String, reason: String? = nil) async -> String? {
        await feedback(FeedbackRequest(op: "send", reason: reason, id: id), ts: ts)
    }

    @discardableResult
    private func feedback(_ request: FeedbackRequest, ts: String) async -> String? {
        guard ratingWrites.insert(ts).inserted else { return nil }
        defer { ratingWrites.remove(ts) }
        let response: FeedbackResponse
        do {
            response = try await client.feedback(instance, request)
        } catch {
            if let error = APIError.from(error) { (ratingError, ratingSaid) = (error, nil) }
            return nil
        }
        (ratingError, ratingSaid) = (nil, response.said)
        ratingRevision += 1
        pageETag = nil                   // the next refresh must fetch the page: this rating is not in the one held
        savedRatings[ts] = (ratingRevision, response.rating)
        for day in days.indices {
            if let row = days[day].rows.firstIndex(where: { $0.id == ts }) {
                days[day].rows[row].rating = response.rating
            }
        }
        if open?.id == ts { open?.rating = response.rating }
        return response.id
    }

    private func keepingNewerRatings(in days: [CycleDay], since revision: Int) -> [CycleDay] {
        guard ratingRevision > revision else { return days }
        var days = days
        for day in days.indices {
            for row in days[day].rows.indices {
                let id = days[day].rows[row].id
                if let saved = savedRatings[id], saved.revision > revision {
                    days[day].rows[row].rating = saved.rating
                }
            }
        }
        return days
    }

    private func run(generation requestedGeneration: Int, _ action: @MainActor () async throws -> Void) async {
        loading = true
        defer { if generation == requestedGeneration { loading = false } }
        do {
            try await action()
            guard generation == requestedGeneration else { return }
            error = nil
        } catch {
            guard generation == requestedGeneration, let apiError = APIError.from(error) else { return }
            self.error = apiError
        }
    }
}
