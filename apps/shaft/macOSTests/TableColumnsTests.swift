import Foundation
import Testing

struct TableColumnsTests {
    @Test func aFittingTableKeepsItsNaturalWidths() {
        let natural: [CGFloat] = [50, 100, 70]
        #expect(TableColumns.fitted(natural: natural, least: [30, 60, 40], floor: 48, width: 300) == natural)
    }

    @Test func aLongWordLeavesRoomForShortColumns() {
        let widths = TableColumns.fitted(natural: [35, 280, 100], least: [35, 500, 60], floor: 48, width: 240)
        #expect(abs(widths.reduce(0, +) - 240) < 0.001)
        #expect(widths[0] == 35)
        #expect(widths[1] >= 80)
        #expect(widths[2] >= 60)
        #expect(widths[2] < 100)
    }

    @Test func tooManyColumnsCanScrollAtTheFloorBudget() {
        let widths = TableColumns.fitted(natural: [280, 280, 280], least: [280, 280, 280], floor: 48, width: 120)
        #expect(widths == [48, 48, 48])
    }

    @Test func degenerateInputsGivePositiveFiniteWidths() {
        #expect(TableColumns.fitted(natural: [], least: [], floor: 48, width: 0).isEmpty)
        for width: CGFloat in [0, -1, .nan] {
            let widths = TableColumns.fitted(natural: [0, -1, .nan, 280], least: [], floor: 48, width: width)
            #expect(widths.count == 4)
            #expect(widths.allSatisfy { $0.isFinite && $0 > 0 })
        }
    }

    @Test func aBareNumericColumnAlignsRight() {
        let source = "| Name | Total |\n| --- | --- |\n| One | 12 |\n| Two | 3.5 |"
        #expect(TableColumns.aligned(source) == "| Name | Total |\n| --- | ---: |\n| One | 12 |\n| Two | 3.5 |")
    }

    @Test func statedLeftAlignmentIsKept() {
        let source = "| Total |\n| :--- |\n| 12 |"
        #expect(TableColumns.aligned(source) == source)
    }

    @Test func emptyHeaderAndBodyCellsGetNoBreakSpaces() {
        let source = "| | A | B |\n|---|---|---|\n| x\\|y | | 2 |\n|z  |1|  3|"
        let expected = "| \u{00A0} | A | B |\n| --- | ---: | ---: |\n| x\\|y | \u{00A0} | 2 |\n|z  |1|  3|"
        #expect(TableColumns.aligned(source) == expected)
    }

    @Test func aTableInsideACodeFenceIsUnchanged() {
        let source = "```markdown\n| | Total |\n| --- | --- |\n| x | 12 |\n| y | |\n```"
        #expect(TableColumns.aligned(source) == source)
    }
}
