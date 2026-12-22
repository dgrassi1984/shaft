import Foundation
import SHAFTKit

@MainActor
struct RatingActions {
    let rate: @MainActor (String, String?) async -> String?
    let clear: @MainActor (String) async -> Void
    let send: @MainActor (String, String?) async -> String?
    let error: @MainActor () -> String?

    /// Up saves at once, down asks for a reason, and tapping a lit thumb clears it.
    func tap(_ thumb: String, current: Rating?) -> RatingTarget? {
        if let current, current.thumb == thumb {
            Task { await clear(current.id) }
        } else if thumb == "up" {
            Task { _ = await rate(thumb, nil) }
        } else {
            return RatingTarget(thumb: thumb, ratingID: nil, reason: "", actions: self)
        }
        return nil
    }

    func sending(_ current: Rating) -> RatingTarget {
        RatingTarget(thumb: current.thumb, ratingID: current.id, reason: current.reason, actions: self)
    }
}

struct RatingTarget: Identifiable {
    let id = UUID()
    let thumb: String
    let ratingID: String?
    let reason: String
    let actions: RatingActions
}

@MainActor
struct RatingSubmission {
    private let target: RatingTarget
    private(set) var ratingID: String?
    private var savedReason: String
    private(set) var error: String?

    init(_ target: RatingTarget) {
        self.target = target
        ratingID = target.ratingID
        savedReason = target.reason
    }

    mutating func finish(reason: String, send: Bool) async {
        let trimmed = reason.trimmingCharacters(in: .whitespacesAndNewlines)
        error = nil
        if ratingID == nil {
            ratingID = await target.actions.rate(target.thumb, trimmed.isEmpty ? nil : trimmed)
            if ratingID != nil { savedReason = trimmed }
        }
        guard let ratingID else {
            error = target.actions.error() ?? "Could not save the rating."
            return
        }
        if send, await target.actions.send(ratingID, trimmed != savedReason ? trimmed : nil) == nil {
            error = target.actions.error() ?? "Could not send the rating."
        }
    }
}
