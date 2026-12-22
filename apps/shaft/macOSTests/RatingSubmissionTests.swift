import Testing

@MainActor
struct RatingSubmissionTests {
    @Test func failedDeliveryKeepsRatingForRetryWithEditedReason() async {
        var rates = 0
        var sends: [String?] = []
        let actions = RatingActions(rate: { _, _ in
            rates += 1
            return "rating"
        }, clear: { _ in }, send: { _, reason in
            sends.append(reason)
            return sends.count == 1 ? nil : "rating"
        }, error: { "Request failed" })
        let target = RatingTarget(thumb: "down", ratingID: nil, reason: "", actions: actions)
        var submission = RatingSubmission(target)
        await submission.finish(reason: "first reason", send: true)
        #expect(submission.error == "Request failed")
        await submission.finish(reason: "edited reason", send: true)
        #expect(submission.error == nil)
        #expect(rates == 1)
        #expect(sends == [nil, "edited reason"])
    }
}
