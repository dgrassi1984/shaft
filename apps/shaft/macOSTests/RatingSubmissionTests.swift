import SHAFTKit
import Testing

private struct RateCall: Equatable, Sendable {
    let thumb: String
    let reason: String?
    let about: String?
}

private struct SendCall: Equatable, Sendable {
    let id: String
    let reason: String?
}

@MainActor
struct RatingSubmissionTests {
    @Test func failedDeliveryKeepsRatingForRetryWithEditedReason() async {
        var rates: [RateCall] = []
        var sends: [String?] = []
        let actions = RatingActions(rate: { thumb, reason, about in
            rates.append(RateCall(thumb: thumb, reason: reason, about: about))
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
        #expect(rates == [RateCall(thumb: "down", reason: "first reason", about: nil)])
        #expect(sends == [nil, "edited reason"])
    }

    /// Issue #486: one-tap "Notification not needed" rates with `about: "delivery"` and sends immediately.
    @Test func notNeededRatesAboutDeliveryAndSendsInOneTap() async {
        var rates: [RateCall] = []
        var sends: [SendCall] = []
        let actions = RatingActions(rate: { thumb, reason, about in
            rates.append(RateCall(thumb: thumb, reason: reason, about: about))
            return "delivery-1"
        }, clear: { _ in }, send: { id, reason in
            sends.append(SendCall(id: id, reason: reason))
            return id
        }, error: { "Request failed" })
        let target = RatingTarget(thumb: "down", ratingID: nil, reason: "", actions: actions)
        var submission = RatingSubmission(target)
        await submission.submitNotNeeded()
        #expect(submission.error == nil)
        #expect(submission.ratingID == "delivery-1")
        #expect(rates == [RateCall(thumb: "down", reason: "Notification not needed", about: "delivery")])
        #expect(sends == [SendCall(id: "delivery-1", reason: nil)])
    }

    /// Issue #486: choosing "Notification not needed" on a kept plain rating replaces it and sends the new id.
    @Test func notNeededReplacesKeptPlainRatingAndSendsNewID() async {
        var rates: [RateCall] = []
        var sends: [SendCall] = []
        let actions = RatingActions(rate: { thumb, reason, about in
            rates.append(RateCall(thumb: thumb, reason: reason, about: about))
            return "delivery-2"
        }, clear: { _ in }, send: { id, reason in
            sends.append(SendCall(id: id, reason: reason))
            return id
        }, error: { "Request failed" })
        let target = RatingTarget(thumb: "down", ratingID: "plain-1", reason: "too long", actions: actions)
        var submission = RatingSubmission(target)
        await submission.submitNotNeeded()
        #expect(submission.error == nil)
        #expect(submission.ratingID == "delivery-2")
        #expect(rates == [RateCall(thumb: "down", reason: "Notification not needed", about: "delivery")])
        #expect(sends == [SendCall(id: "delivery-2", reason: nil)])
    }

    /// Issue #486: retrying "Notification not needed" after a failed send reuses the saved delivery rating.
    @Test func notNeededRetryAfterFailedSendDoesNotRateTwice() async {
        var rates: [RateCall] = []
        var sends: [SendCall] = []
        let actions = RatingActions(rate: { thumb, reason, about in
            rates.append(RateCall(thumb: thumb, reason: reason, about: about))
            return "delivery-\(rates.count)"
        }, clear: { _ in }, send: { id, reason in
            sends.append(SendCall(id: id, reason: reason))
            return sends.count == 1 ? nil : id
        }, error: { "Request failed" })
        let target = RatingTarget(thumb: "down", ratingID: nil, reason: "", actions: actions)
        var submission = RatingSubmission(target)
        await submission.submitNotNeeded()
        #expect(submission.error == "Request failed")
        await submission.submitNotNeeded()
        #expect(submission.error == nil)
        #expect(rates == [RateCall(thumb: "down", reason: "Notification not needed", about: "delivery")])
        #expect(sends == [SendCall(id: "delivery-1", reason: nil), SendCall(id: "delivery-1", reason: nil)])
    }

    /// Issue #486: switching to a plain thumbs down after a failed delivery send rates again with `about: nil`.
    @Test func plainSendAfterFailedNotNeededRatesAgainWithoutAbout() async {
        var rates: [RateCall] = []
        var sends: [SendCall] = []
        let actions = RatingActions(rate: { thumb, reason, about in
            rates.append(RateCall(thumb: thumb, reason: reason, about: about))
            return rates.count == 1 ? "delivery-1" : "plain-2"
        }, clear: { _ in }, send: { id, reason in
            sends.append(SendCall(id: id, reason: reason))
            return sends.count == 1 ? nil : id
        }, error: { "Request failed" })
        let target = RatingTarget(thumb: "down", ratingID: nil, reason: "", actions: actions)
        var submission = RatingSubmission(target)
        await submission.submitNotNeeded()
        #expect(submission.error == "Request failed")
        await submission.finish(reason: "wrong total", send: true)
        #expect(submission.error == nil)
        #expect(submission.ratingID == "plain-2")
        #expect(rates == [
            RateCall(thumb: "down", reason: "Notification not needed", about: "delivery"),
            RateCall(thumb: "down", reason: "wrong total", about: nil),
        ])
        #expect(sends == [
            SendCall(id: "delivery-1", reason: nil),
            SendCall(id: "plain-2", reason: nil),
        ])
    }

    /// Issue #486: "Send" on an unsent delivery rating sends it in one tap without opening the reason sheet.
    @Test func sendingKeptDeliveryRatingResendsInOneTapWithoutSheet() async {
        let plain = Rating(id: "plain-1", thumb: "down", reason: "wrong total")
        let delivery = Rating(id: "delivery-1", thumb: "down", reason: "Notification not needed", about: "delivery")
        let (stream, continuation) = AsyncStream.makeStream(of: SendCall.self)
        let actions = RatingActions(
            rate: { _, _, _ in
                Issue.record("must not rate again when resending a kept delivery rating")
                return nil
            },
            clear: { _ in },
            send: { id, reason in
                continuation.yield(SendCall(id: id, reason: reason))
                continuation.finish()
                return id
            },
            error: { nil }
        )
        let sheetTarget = actions.sending(plain)
        #expect(sheetTarget?.ratingID == "plain-1")
        #expect(sheetTarget?.reason == "wrong total")
        #expect(sheetTarget?.about == nil)
        #expect(actions.sending(delivery) == nil)
        var iterator = stream.makeAsyncIterator()
        let sent = await iterator.next()
        #expect(sent == SendCall(id: "delivery-1", reason: nil))
    }
}
