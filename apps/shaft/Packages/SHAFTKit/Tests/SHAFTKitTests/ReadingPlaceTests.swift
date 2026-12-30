import Foundation
import Testing
@testable import SHAFTKit

/// bug: in the side panel a change above what was being read moved it, for the page kept only its offset.
struct ReadingPlaceTests {
    private func found(_ line: String, in old: String, then new: String) -> String? {
        let offset = (old as NSString).range(of: line).location
        guard let place = ReadingPlace(text: old, at: offset + 1).found(in: new) else { return nil }
        #expect((old as NSString).substring(from: place.old).hasPrefix((new as NSString).substring(from: place.new)
            .components(separatedBy: "\n")[0]))
        return (new as NSString).substring(from: place.new).components(separatedBy: "\n")[0]
    }

    @Test func theLineInSightIsFoundBelowAChange() {
        #expect(found("The gate is red.", in: "Mint.\nThe gate is red.\nBees.", then: "Mint 🌿.\nSage.\nThe gate is red.\nBees.")
            == "The gate is red.")
    }

    @Test func theNextLineIsHeldWhenTheOneInSightWasRewritten() {
        #expect(found("The gate is red.", in: "Mint.\nThe gate is red.\nBees.", then: "Mint.\nThe gate is blue.\nBees.") == "Bees.")
    }

    @Test func aLineWrittenTwiceIsToldByItsNeighbors() throws {
        let old = "East\nEmpty bed.\nWest\nEmpty bed.\nNorth"
        let new = "Gate\nWall\nEast\nEmpty bed.\nWest\nEmpty bed.\nNorth"
        let second = (old as NSString).range(of: "Empty bed.", options: .backwards).location
        let place = try #require(ReadingPlace(text: old, at: second).found(in: new))
        #expect(place.old == second)
        #expect(place.new == (new as NSString).range(of: "Empty bed.", options: .backwards).location)
    }

    @Test func nothingIsHeldInATextWithNothingInCommon() {
        #expect(found("The gate is red.", in: "Mint.\nThe gate is red.", then: "Sage.\nBees.") == nil)
        #expect(ReadingPlace(text: "", at: 0).found(in: "") == nil)
        #expect(ReadingPlace(text: "Mint.", at: 90).found(in: "Mint.")?.new == 0)
    }
}
