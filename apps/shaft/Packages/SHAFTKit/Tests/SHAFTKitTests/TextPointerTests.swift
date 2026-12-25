import CoreGraphics
import Foundation
@testable import SHAFTKit
import Testing

struct TextPointerTests {
    /// A sheet: a heading row, then two rows, the numbers at the right of 100-point columns.
    private let sheet = [
        ScreenText("Item", .init(x: 4, y: 0, width: 30, height: 12)),
        ScreenText("May", .init(x: 104, y: 0, width: 25, height: 12)),
        ScreenText("June", .init(x: 204, y: 1, width: 28, height: 12)),
        ScreenText("Rent", .init(x: 4, y: 20, width: 30, height: 12)),
        ScreenText("12.50", .init(x: 160, y: 20, width: 36, height: 12)),
        ScreenText("12.50", .init(x: 260, y: 21, width: 36, height: 12)),
        ScreenText("Food", .init(x: 4, y: 40, width: 30, height: 12)),
        ScreenText("112.50", .init(x: 154, y: 40, width: 42, height: 12)),
        ScreenText("12.50", .init(x: 260, y: 40, width: 36, height: 12)),
    ]

    private func index(_ found: TextPointer.Found) -> Int? {
        if case .one(let hit) = found { hit.index } else { nil }
    }

    @Test func pointsOnlyWhenThereIsOnePlace() {
        #expect(index(TextPointer.find("112.50", in: sheet)) == 7)
        #expect(index(TextPointer.find(" RENT ", in: sheet)) == 3)
        #expect(TextPointer.find("12.50", in: sheet) == .many(["Rent | 12.50 | 12.50", "Rent | 12.50 | 12.50", "Food | 112.50 | 12.50"]))
        #expect(TextPointer.find("99", in: sheet) == .none)
        #expect(TextPointer.find("", in: sheet) == .none)
        #expect(TextPointer.find("12.50", in: []) == .none)
    }

    @Test func rowAndColumnChooseTheCell() {
        #expect(index(TextPointer.find("12.50", row: "Food", in: sheet)) == 8)
        #expect(index(TextPointer.find("12.50", row: "Rent", column: "May", in: sheet)) == 4)
        #expect(index(TextPointer.find("12.50", row: "Rent", column: "June", in: sheet)) == 5)
        #expect(TextPointer.find("12.50", row: "Rent", in: sheet) == .many(["Rent | 12.50 | 12.50", "Rent | 12.50 | 12.50"]))
        #expect(index(TextPointer.find("Rent", column: "Item", in: sheet)) == 3)
        // Right under right: a wide number reaches under the heading before its own.
        let right = [ScreenText("May", .init(x: 170, y: 0, width: 26, height: 12)), ScreenText("June", .init(x: 268, y: 0, width: 28, height: 12)),
                     ScreenText("7", .init(x: 190, y: 20, width: 6, height: 12)), ScreenText("7", .init(x: 290, y: 20, width: 6, height: 12))]
        #expect(index(TextPointer.find("7", column: "May", in: right)) == 2)
        #expect(index(TextPointer.find("7", column: "June", in: right)) == 3)
        // A label that was not read never widens the search back to every place.
        #expect(TextPointer.find("112.50", row: "Travel", in: sheet) == .none)
        #expect(TextPointer.find("112.50", column: "June", in: sheet) == .none)
    }

    @Test func aPartIsWholeWordsAndWholeNumbers() throws {
        let line = ScreenText("7.2 Either party’s notice is 30 days, at 1.250,00 – net", .init(x: 0, y: 0, width: 400, height: 14))
        for absent in ["part", "50", "250,00", "1.250", "0 days"] {
            #expect(TextPointer.find(absent, in: [line]) == .none, "\(absent)")
        }
        for (asked, shown) in [("party's notice", "party’s notice"), ("30 days", "30 days"), ("1.250,00 - net", "1.250,00 – net"),
                               ("7.2", "7.2")] {
            guard case .one(let hit) = TextPointer.find(asked, in: [line]) else { Issue.record("\(asked)"); continue }
            #expect(line.text[try #require(hit.range)] == shown)
        }
        #expect(TextPointer.find("5", in: [ScreenText("-5", .init(x: 0, y: 0, width: 20, height: 10))]) == .none)
        #expect(TextPointer.find("5", in: [ScreenText("\u{2212}5", .init(x: 0, y: 0, width: 20, height: 10))]) == .none)
        #expect(TextPointer.find("is", in: [ScreenText("is it, or is it not", .init(x: 0, y: 0, width: 90, height: 10))])
                == .many(["is it, or is it not", "is it, or is it not"]))
    }

    @Test func aPassageOverTwoLinesIsFoundByItsFirstWords() throws {
        let lines = [ScreenText("8.1 The parties agree to limit", .init(x: 0, y: 0, width: 300, height: 14)),
                     ScreenText("liability to direct damages only.", .init(x: 0, y: 18, width: 300, height: 14))]
        #expect(index(TextPointer.find("The parties agree to limit liability to direct damages", in: lines)) == 0)
        #expect(TextPointer.find("The parties agree never", in: lines) == .none)
        // A line that goes on otherwise is another clause.
        #expect(TextPointer.find("The parties agree to terminate this contract", in: lines) == .none)
    }

    @Test func readsRowsFromTopToBottomAndLeftToRight() {
        #expect(TextPointer.rows(sheet.reversed()) == ["Item | May | June", "Rent | 12.50 | 12.50", "Food | 112.50 | 12.50"])
        #expect(TextPointer.rows([]) == [])
    }

    @Test func anOutlineIsHiddenWhileAnotherAppsWindowIsOverIt() {
        let place = CGRect(x: 100, y: 100, width: 40, height: 20)
        let all = CGRect(x: 0, y: 0, width: 500, height: 500)
        let shared = ScreenWindow(id: 1, pid: 10, layer: 0, frame: all)
        func covered(_ above: ScreenWindow...) -> Bool {
            SharedWindowPolicy.isCovered(place, of: 1, in: above + [shared, .init(id: 9, pid: 30, layer: 0, frame: all)], except: 99)
        }
        #expect(!covered())   // a window behind it does not matter
        // A transparent overlay over the whole screen (another tool's) must not stop every pointer; a second window still does.
        let overlay = ScreenWindow(id: 7, pid: 70, layer: 0, frame: all), other = ScreenWindow(id: 8, pid: 80, layer: 0, frame: all)
        #expect(SharedWindowPolicy.isCovered(place, of: 1, in: [overlay, shared], except: 99))
        #expect(!SharedWindowPolicy.isCovered(place, of: 1, in: [overlay, shared], except: 99, seeThrough: [7]))
        #expect(SharedWindowPolicy.isCovered(place, of: 1, in: [other, overlay, shared], except: 99, seeThrough: [7]))
        #expect(covered(.init(id: 2, pid: 20, layer: 0, frame: all)))
        #expect(covered(.init(id: 2, pid: 10, layer: 0, frame: all)))   // a dialog of the same app
        #expect(!covered(.init(id: 2, pid: 99, layer: 3, frame: all)))   // SHAFT's own panels
        #expect(covered(.init(id: 2, pid: 99, layer: 0, frame: all)))    // its chat window
        #expect(!covered(.init(id: 2, pid: 20, layer: 25, frame: all)))   // the menu bar's level
        #expect(!covered(.init(id: 2, pid: 20, layer: 0, frame: .init(x: 200, y: 0, width: 100, height: 500))))
    }

    @Test func aSmallFlickerIsNotAChange() {
        let base = [UInt8](repeating: 200, count: 100)
        var cursor = base
        cursor[4] = 0
        #expect(!SharedWindowPolicy.differs(base, cursor))
        #expect(SharedWindowPolicy.differs(base, [UInt8](repeating: 180, count: 100)))
        #expect(SharedWindowPolicy.differs(base, []))
        #expect(SharedWindowPolicy.differs(base, cursor, by: 1))   // a changed cell must not be lost in its row's average
    }
}
