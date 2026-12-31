import Foundation
import Testing
@testable import SHAFTKit

struct CommentPlaceFixtureTests {
    private struct Fixture: Decodable {
        let name: String
        let text: String
        let place: CommentPlace
        let want: [Int]?
        let sure: String?
    }

    @Test func sharedCommentPlaces() throws {
        let fixturesURL = URL(filePath: #filePath)
            .deletingLastPathComponent()  // SHAFTKitTests
            .deletingLastPathComponent()  // Tests
            .deletingLastPathComponent()  // SHAFTKit
            .deletingLastPathComponent()  // Packages
            .deletingLastPathComponent()  // shaft
            .appending(path: "Editor/cases/comment-place.json")
        let fixtures = try JSONDecoder().decode([Fixture].self, from: Data(contentsOf: fixturesURL))
        for fixture in fixtures {
            let thread = CommentThread(id: "example", doc: "example.md", by: "operator", state: "open",
                                       created: Date(timeIntervalSince1970: 0), anchor: nil, docChanged: true,
                                       posts: [], unsectioned: [], place: .found(fixture.place))
            let placed = Anchoring.locatePlace(fixture.place, in: fixture.text)
            #expect(placed?.sure == fixture.sure, "\(fixture.name)")
            let actual = Anchoring.locate(thread, in: fixture.text)
            #expect(actual.map { [$0.range.location, NSMaxRange($0.range)] } == fixture.want, "\(fixture.name)")
            if let actual {
                #expect(actual.loose == (fixture.place.loose || fixture.sure != "one"), "\(fixture.name)")
            }
        }
    }
}
