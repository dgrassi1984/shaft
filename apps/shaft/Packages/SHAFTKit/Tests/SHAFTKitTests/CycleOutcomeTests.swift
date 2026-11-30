import Foundation
import Testing
@testable import SHAFTKit

/// The Cycles panel was unreadable: "claimed yes" beside a "yes" pill, and day lines in claim jargon. One outcome mark
/// and plain counts replace them; an unjudged claim must never read as checked.
struct CycleOutcomeTests {
    @Test func aVerdictWinsOverTheClaim() {
        #expect(CycleOutcome(kind: "cycle", claim: "yes", verdict: "partial") == .judged(.partial))
        #expect(CycleOutcome(kind: "cycle", claim: "yes", verdict: "partial").label == "Partly done")
        #expect(CycleOutcome(kind: "cycle", claim: "no", verdict: "yes").label == "Done")
    }

    @Test func anUnjudgedClaimSaysItIsUnchecked() {
        let outcome = CycleOutcome(kind: "cycle", claim: "yes", verdict: nil)
        #expect(outcome == .claimed(.yes))
        #expect(outcome.label == "Says done, unchecked")
        #expect(outcome.label != CycleOutcome.judged(.yes).label)
        #expect(!outcome.fellShort)
    }

    @Test func noFinishAndOddClaimsAreUnfinished() {
        #expect(CycleOutcome(kind: "cycle", claim: nil, verdict: nil) == .unfinished)
        #expect(CycleOutcome(kind: "cycle", claim: "maybe", verdict: "weird") == .unfinished)
        #expect(CycleOutcome.unfinished.fellShort)
    }

    @Test func sleepAndReflectionHaveNoOutcome() {
        #expect(CycleOutcome(kind: "sleep", claim: "yes", verdict: "yes") == .none)
        #expect(CycleOutcome.none.label.isEmpty)
    }

    @Test func dayCountsListOnlyWhatIsThere() throws {
        let object: [String: Any] = ["cycles": 33, "yes": 32, "partial": 1, "no": 0, "none": 0, "judged": 18,
                                     "for_you": 3, "delivered": 5, "fell_short": 1]
        let counts = try SHAFTJSON.decoder().decode(CycleDay.Counts.self,
                                                    from: JSONSerialization.data(withJSONObject: object))
        #expect(CycleWords.counts(counts) == "33 cycles · 3 you asked · 5 sent to you · 1 fell short")
        #expect(!CycleWords.counts(counts).contains("claimed"))
    }

    @Test func anOlderServerWithoutTheNewCountsStillDecodes() throws {
        let object: [String: Any] = ["cycles": 1, "yes": 1, "partial": 0, "no": 0, "none": 0, "judged": 0,
                                     "for_you": 0]
        let counts = try SHAFTJSON.decoder().decode(CycleDay.Counts.self,
                                                    from: JSONSerialization.data(withJSONObject: object))
        #expect(counts.delivered == nil)
        #expect(CycleWords.counts(counts) == "1 cycle")
    }

    @Test func daysReadPlainly() throws {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = try #require(TimeZone(identifier: "Europe/Rome"))
        let today = try #require(calendar.date(from: DateComponents(year: 2026, month: 11, day: 30, hour: 11)))
        #expect(CycleWords.day("2026-11-30", today: today, calendar: calendar) == "Today")
        #expect(CycleWords.day("2026-11-29", today: today, calendar: calendar) == "Yesterday")
        #expect(CycleWords.day("2026-11-28", today: today, calendar: calendar) == "Sat 28 Nov")
        #expect(CycleWords.day("2025-11-28", today: today, calendar: calendar) == "Fri 28 Nov 2025")
        #expect(CycleWords.day("garbage", today: today, calendar: calendar) == "garbage")
    }

    @Test func nextCheckSaysWhenInWords() {
        #expect(CycleWords.nextCheck(.init(next: "11:30", skipped: "", paused: false)) == "Next check at 11:30")
        #expect(CycleWords.nextCheck(.init(next: "due", skipped: "", paused: false)) == "Next check now")
        #expect(CycleWords.nextCheck(.init(next: "paused", skipped: "", paused: true)).hasPrefix("Paused"))
        #expect(CycleWords.nextCheck(.init(next: "never", skipped: "", paused: false)) == "No timed checks")
        #expect(CycleWords.nextCheck(.init(next: "unknown", skipped: "x", paused: false)) == "Next check unknown")
    }
}
