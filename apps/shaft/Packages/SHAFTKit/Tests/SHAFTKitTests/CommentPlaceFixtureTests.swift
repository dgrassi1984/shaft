import Foundation
import Testing
@testable import SHAFTKit

struct CommentPlaceFixtureTests {
    private struct Fixture: Decodable {
        let name: String
        let text: String
        let place: CommentPlace
        let want: [Int]?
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
            let actual = Anchoring.locate(thread, in: fixture.text).map { [$0.range.location, NSMaxRange($0.range)] }
            #expect(actual == fixture.want, "\(fixture.name)")
        }
    }
}
