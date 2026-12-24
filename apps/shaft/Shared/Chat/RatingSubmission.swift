import Foundation
import SHAFTKit

@MainActor
struct RatingActions {
    let rate: @MainActor (String, String?, String?) async -> String?
    let clear: @MainActor (String) async -> Void
    let send: @MainActor (String, String?) async -> String?
    let error: @MainActor () -> String?

    /// Up saves at once, down asks for a reason, and tapping a lit thumb clears it.
    func tap(_ thumb: String, current: Rating?) -> RatingTarget? {
        if let current, current.thumb == thumb {
            Task { await clear(current.id) }
        } else if thumb == "up" {
            Task { _ = await rate(thumb, nil, nil) }
        } else {
            return RatingTarget(thumb: thumb, ratingID: nil, reason: "", actions: self)
        }
        return nil
    }

    /// A kept delivery rating sends at once without opening the sheet; any other opens the sheet with its reason.
    func sending(_ current: Rating) -> RatingTarget? {
        if current.isAboutDelivery {
            Task { _ = await send(current.id, nil) }
            return nil
        }
        return RatingTarget(thumb: current.thumb, ratingID: current.id, reason: current.reason,
                            about: current.about, actions: self)
    }
}

struct RatingTarget: Identifiable {
    let id = UUID()
    let thumb: String
    let ratingID: String?
    let reason: String
    let about: String?
    let actions: RatingActions

    init(thumb: String, ratingID: String?, reason: String, about: String? = nil, actions: RatingActions) {
        self.thumb = thumb
        self.ratingID = ratingID
        self.reason = reason
        self.about = about
        self.actions = actions
    }
}

@MainActor
struct RatingSubmission {
    static let deliveryAbout = "delivery"
    static let deliveryReason = "Notification not needed"

    private let target: RatingTarget
    private(set) var ratingID: String?
    private var savedReason: String
    private var savedAbout: String?
    private(set) var error: String?

    init(_ target: RatingTarget) {
        self.target = target
        ratingID = target.ratingID
        savedReason = target.reason
        savedAbout = target.about
    }

    mutating func finish(reason: String, send: Bool) async {
        let trimmed = reason.trimmingCharacters(in: .whitespacesAndNewlines)
        error = nil
        let id: String
        if let existing = ratingID, savedAbout == nil {
            id = existing
        } else {
            guard let created = await target.actions.rate(target.thumb, trimmed.isEmpty ? nil : trimmed, nil) else {
                error = target.actions.error() ?? "Could not save the rating."
                return
            }
            ratingID = created
            savedReason = trimmed
            savedAbout = nil
            id = created
        }
        if send, await target.actions.send(id, trimmed != savedReason ? trimmed : nil) == nil {
            error = target.actions.error() ?? "Could not send the rating."
        }
    }

    /// One-tap "Notification not needed": rate with `about: "delivery"` (replacing any kept plain rating), then send.
    mutating func submitNotNeeded() async {
        error = nil
        let id: String
        if let existing = ratingID, savedAbout == Self.deliveryAbout {
            id = existing
        } else {
            guard let created = await target.actions.rate("down", Self.deliveryReason, Self.deliveryAbout) else {
                error = target.actions.error() ?? "Could not save the rating."
                return
            }
            ratingID = created
            savedReason = Self.deliveryReason
            savedAbout = Self.deliveryAbout
            id = created
        }
        if await target.actions.send(id, nil) == nil {
            error = target.actions.error() ?? "Could not send the rating."
        }
    }
}
