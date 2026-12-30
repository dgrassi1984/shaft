import Foundation
import Testing
@testable import SHAFTKit

/// The cases the document editor and the server are held to as well: a suggestion looks the same wherever it is drawn.
struct WordDiffCasesTests {
    struct Case: Decodable {
        let name, old, new: String
        let shown: [[String]]
    }

    @Test func suggestionsReadAsTheEditorAndTheServerDrawThem() throws {
        var app = URL(filePath: #filePath)
        for _ in 0..<5 { app.deleteLastPathComponent() }
        let cases = try JSONDecoder().decode([Case].self, from: Data(contentsOf: app.appending(path: "Editor/cases/word-diff.json")))
        #expect(cases.count > 30)
        for one in cases {
            let shown = WordDiff.runs(before: one.old, after: one.new).map { run in
                [run.kind == .same ? "=" : run.kind == .removed ? "-" : "+", run.text]
            }
            #expect(shown == one.shown, "\(one.name)")
        }
    }
}
