import Testing

struct TableColumnsTests {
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
