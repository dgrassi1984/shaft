import Foundation
import Testing
@testable import SHAFTKit

struct DocumentChangesTests {
    private static let labels = DocumentChanges.Labels(
        imageAdded: "Image added", imageRemoved: "Image removed",
        lineAdded: "Divider added", lineRemoved: "Divider removed"
    )

    private func marked(_ before: String, _ after: String) throws -> DocumentChanges {
        let changes = DocumentChanges.marked(
            before: AgentMarkdown.normalized(before), after: AgentMarkdown.normalized(after), labels: Self.labels
        )
        return try #require(changes)
    }

    private func parse(_ source: String) throws -> AttributedString {
        try AttributedString(markdown: source, options: .init(interpretedSyntax: .full))
    }

    private func compact(_ text: String) -> String {
        // A divider reads as a sign of its own.
        text.filter { !$0.isWhitespace && $0 != "\u{200B}" && $0 != "⸻" }
    }

    private func expectBothVersions(_ source: String, before: String, after: String,
                                    context: Comment? = nil, sourceLocation: SourceLocation = #_sourceLocation) throws {
        let parsed = try parse(source)
        var old = ""
        var new = ""
        for run in parsed.runs {
            let text = String(parsed[run.range].characters)
            let mark = DocumentChanges.mark(in: run.link)
            let link = mark == nil ? run.link : mark?.target.flatMap { URL(string: $0) }
            if run.imageURL != nil || Footnotes.referenceNumber(in: link, text: text) != nil { continue }
            switch mark?.kind {
            case .added: new += text
            case .removed: old += text
            case .note, .gone: break
            case nil:
                old += text
                new += text
            }
        }
        #expect(compact(old) == compact(RenderedText.plain(before)), context, sourceLocation: sourceLocation)
        #expect(compact(new) == compact(RenderedText.plain(after)), context, sourceLocation: sourceLocation)
    }

    private func markedText(in source: String, kind: DocumentChanges.Kind) throws -> String {
        let parsed = try parse(source)
        return parsed.runs.filter { DocumentChanges.mark(in: $0.link)?.kind == kind }
            .map { String(parsed[$0.range].characters) }.joined()
    }

    @Test func replacesOneWordExactly() throws {
        let changes = try marked("The bakery sells rye at dawn.\n", "The bakery sells oat at dawn.\n")
        #expect(changes.source == "The bakery sells [~~rye~~](shaft-change:removed)[~~oat~~](shaft-change:added) at dawn.\n")
        #expect(changes.count == 1)
        #expect(!changes.unseen)
    }

    @Test func replacingTheOnlyWordInAParagraphIsOnePlace() throws {
        let changes = try marked("Rye.\n", "Oat.\n")
        #expect(changes.source == "[~~Rye.~~](shaft-change:removed) [~~Oat.~~](shaft-change:added)\n")
        #expect(changes.count == 1)
    }

    @Test func adjacentWordReplacementsJoinIntoOnePlace() throws {
        let changes = try marked("The bakery sells dark rye every morning.\n", "The bakery sells sweet oat every morning.\n")
        #expect(changes.source.contains("[~~dark rye~~](shaft-change:removed)[~~sweet oat~~](shaft-change:added)"))
        #expect(changes.count == 1)
    }

    @Test func paragraphInsertionAndRemovalKeepUnchangedParagraphBytes() throws {
        let top = "The **bakery** opens.\n"
        let middle = "The oven  stays warm.\n"
        let end = "The *last* tray rests.\n"
        let before = top + "\nThe mill delivers flour.\n\n" + middle + "\n" + end
        let after = top + "\n" + middle + "\nSeedlings need shade.\n\n" + end
        let changes = try marked(before, after)
        #expect(changes.count == 2)
        #expect(changes.source.utf8.starts(with: top.utf8))
        #expect(changes.source.components(separatedBy: "\n\n").filter { !$0.contains("shaft-change:") }.joined(separator: "\n").utf8
            .elementsEqual((top + middle + end).utf8))
        #expect(changes.source.contains("[~~The mill delivers flour.~~](shaft-change:removed)"))
        #expect(changes.source.contains("[~~Seedlings need shade.~~](shaft-change:added)"))
        try expectBothVersions(changes.source, before: before, after: after)
    }

    @Test func retainedAndChangedBoldItalicAndCodeKeepTheirStyles() throws {
        let before = "**Today** bring **rye** and *buns* here. Then take `tray A` to the *warm* oven by `slot 1`."
        let after = "**Today** bring **oat** and *rolls* here. Then take `tray B` to the *warm* oven by `slot 1`."
        let changes = try marked(before, after)
        // Read in the source: Foundation tells no style inside a link, and a mark is one.
        for written in ["**Today** bring ", "[~~**rye**~~](shaft-change:removed)", "[~~**oat**~~](shaft-change:added)",
                        "[~~*buns*~~](shaft-change:removed)", "[~~*rolls*~~](shaft-change:added)",
                        "[~~`tray A`~~](shaft-change:removed)", "[~~`tray B`~~](shaft-change:added)",
                        " to the *warm* oven by `slot 1`."] {
            #expect(changes.source.contains(written), "Lost style or change mark: \(written)")
        }
        try expectBothVersions(changes.source, before: before, after: after)
    }

    @Test func formattingOnlyChangeMarksTheWordThatBecameBold() throws {
        let changes = try marked("The village bakes rye at dawn.", "The village bakes **rye** at dawn.")
        #expect(changes.count == 1)
        #expect(!changes.unseen)
        #expect(try markedText(in: changes.source, kind: .removed) == "rye")
        #expect(changes.source.contains("[~~**rye**~~](shaft-change:added)"))
    }

    @Test func headingWordChangeKeepsTheHeadingLevel() throws {
        let changes = try marked("## Village oven schedule\n", "## Village garden schedule\n")
        #expect(changes.count == 1)
        #expect(changes.source == "## Village [~~oven~~](shaft-change:removed)[~~garden~~](shaft-change:added) schedule\n")
    }

    @Test func headingLevelChangeKeepsOneHeadingAtTheNewLevel() throws {
        let changes = try marked("## Village oven schedule\n", "### Village oven schedule\n")
        let headings = changes.source.split(separator: "\n").filter { $0.hasPrefix("#") }
        #expect(headings.count == 1)
        #expect(headings.first?.hasPrefix("### ") == true)
        #expect(changes.count == 1)
        #expect(!changes.unseen)
    }

    @Test func bulletNumberedAndNestedChangesKeepTheirMarkersAndDepth() throws {
        let before = "- Gather rye for tomorrow.\n  - Use the green basket.\n\n1. Warm the oven slowly.\n2. Check both trays.\n"
        let after = "- Gather oats for tomorrow.\n  - Use the blue basket.\n\n1. Warm the oven slowly.\n2. Check both shelves.\n"
        let changes = try marked(before, after)
        #expect(changes.count == 3)
        #expect(changes.source.contains("- Gather [~~rye~~](shaft-change:removed)[~~oats~~](shaft-change:added) for tomorrow."))
        #expect(changes.source.contains("\n  - Use the [~~green~~](shaft-change:removed)[~~blue~~](shaft-change:added) basket."))
        #expect(changes.source.contains("\n2. Check both [~~trays~~](shaft-change:removed)[~~shelves~~](shaft-change:added)."))
        try expectBothVersions(changes.source, before: before, after: after)
    }

    @Test func tickingATaskKeepsOneCheckedItemAndCountsOnce() throws {
        let changes = try marked("- [ ] Water the herb bed.\n- Sweep the path.\n",
                                 "- [x] Water the herb bed.\n- Sweep the path.\n")
        #expect(changes.source.split(separator: "\n").count == 2)
        #expect(changes.source.hasPrefix("- [x] "))
        #expect(changes.source.hasSuffix("\n- Sweep the path.\n"))
        #expect(changes.count == 1)
        #expect(!changes.unseen)
    }

    @Test func removedTightListItemStaysBetweenItsNeighborsWithoutBlankLines() throws {
        let before = "- Water the sage.\n- Move the spare tray.\n- Gather the mint.\n"
        let after = "- Water the sage.\n- Gather the mint.\n"
        let changes = try marked(before, after)
        #expect(changes.source == "- Water the sage.\n- [~~Move the spare tray.~~](shaft-change:removed)\n- Gather the mint.\n")
        #expect(changes.count == 1)
        try expectBothVersions(changes.source, before: before, after: after)
    }

    @Test func changedLinkTextRetainsTheDestinationOnTheAddedText() throws {
        let url = "https://bakery.example/menu"
        let before = "Read the [oven](\(url)) plan before dawn."
        let after = "Read the [baking](\(url)) plan before dawn."
        let changes = try marked(before, after)
        #expect(changes.count == 1)
        #expect(try markedText(in: changes.source, kind: .removed) == "oven")
        let parsed = try parse(changes.source)
        let added = try #require(parsed.runs.first { DocumentChanges.mark(in: $0.link)?.kind == .added })
        #expect(String(parsed[added.range].characters) == "baking")
        #expect(DocumentChanges.mark(in: added.link)?.target == url)
        try expectBothVersions(changes.source, before: before, after: after)
    }

    @Test func linkTargetAndStruckFlagRoundTripThroughTheMarkURL() throws {
        let before = "Check the [~~seed map~~](https://garden.example/old) before planting."
        let target = "https://garden.example/bed%20map?plot=2&crop=mint#north"
        let after = "Check the [~~seed map~~](\(target)) before planting."
        let changes = try marked(before, after)
        #expect(changes.count == 1)
        #expect(changes.source.contains("shaft-change:added,struck?to="))
        let parsed = try parse(changes.source)
        let added = try #require(parsed.runs.first { DocumentChanges.mark(in: $0.link)?.kind == .added })
        let mark = try #require(DocumentChanges.mark(in: added.link))
        #expect(mark == .init(kind: .added, struck: true, target: target))
        let encoded = try #require(added.link?.absoluteString.uppercased())
        #expect(encoded.contains("%2520") && encoded.contains("%26") && encoded.contains("%23"))
        #expect(DocumentChanges.mark(in: URL(string: target)) == nil)
        #expect(DocumentChanges.mark(in: URL(string: "shaft-change:unknown")) == nil)
        #expect(DocumentChanges.mark(in: nil) == nil)
        try expectBothVersions(changes.source, before: before, after: after)
    }

    @Test func unchangedBareAddressInAnEditedParagraphIsOneLink() throws {
        let url = "https://bakery.example/oven?tray=2&batch=rye"
        let before = "Read \(url) before mixing the dough."
        let after = "Read \(url) before shaping the dough."
        let changes = try marked(before, after)
        let parsed = try parse(changes.source)
        let linked = parsed.runs.filter { $0.link?.absoluteString == url }
        #expect(linked.count == 1)
        #expect(linked.map { String(parsed[$0.range].characters) } == [url])
        #expect(changes.count == 1)
        try expectBothVersions(changes.source, before: before, after: after)
    }

    @Test func removingALinkDefinitionDoesNotInvalidateTheOldRenderedText() throws {
        let before = "See the [seed plan][plan] today.\n\n[plan]: https://garden.example/spring\n"
        let after = "See the seed plan today.\n"
        let changes = try marked(before, after)
        #expect(changes.count == 1)
        #expect(changes.unseen)
        try expectBothVersions(changes.source, before: before, after: after)
    }

    @Test func exclamationBeforeAChangeDoesNotTurnTheMarkIntoAnImage() throws {
        let before = "Wow!Rye is ready for the village oven."
        let after = "Wow!Oat is ready for the village oven."
        let changes = try marked(before, after)
        let parsed = try parse(changes.source)
        #expect(parsed.runs.allSatisfy { $0.imageURL == nil })
        #expect(try markedText(in: changes.source, kind: .removed) == "Rye")
        #expect(try markedText(in: changes.source, kind: .added) == "Oat")
        try expectBothVersions(changes.source, before: before, after: after)
    }

    @Test(arguments: [#"1\."#, #"\-"#])
    func listLookingTextInsideAnAddedMarkStaysParagraphText(_ prefix: String) throws {
        let before = "Bake the village buns before dawn."
        let after = "\(prefix) Bake the village buns before dawn."
        let changes = try marked(before, after)
        let parsed = try parse(changes.source)
        #expect(parsed.runs.allSatisfy { run in
            guard let blocks = run.presentationIntent?.components, blocks.count == 1,
                  let block = blocks.first, case .paragraph = block.kind else { return false }
            return true
        })
        #expect(compact(try markedText(in: changes.source, kind: .added)) == prefix.filter { $0 != "\\" })
        try expectBothVersions(changes.source, before: before, after: after)
    }

    @Test func literalMarkdownPunctuationSurvivesInsideAMark() throws {
        let before = "Paint the bakery sign with chalk before dawn."
        let after = ##"Paint the bakery sign with \* \_ \` \[ \] \| \< \& \# \~ before dawn."##
        let changes = try marked(before, after)
        #expect(compact(try markedText(in: changes.source, kind: .added)) == "*_`[]|<&#~")
        try expectBothVersions(changes.source, before: before, after: after)
    }

    @Test func insertingTheFirstFootnoteDoesNotMarkRenumberedReferences() throws {
        let before = "Sage grows slowly[^sage]. Mint spreads fast[^mint].\n\n[^sage]: Save a clay pot.\n[^mint]: Leave a wide border.\n"
        let after = "Chives need sun[^chives].\n\nSage grows slowly[^sage]. Mint spreads fast[^mint].\n\n"
            + "[^chives]: Choose the south bed.\n[^sage]: Save a clay pot.\n[^mint]: Leave a wide border.\n"
        let changes = try marked(before, after)
        #expect(changes.source.contains("Sage grows slowly[²](shaft-footnote:2). Mint spreads fast[³](shaft-footnote:3)."))
        #expect(changes.source.contains("2. Save a clay pot.\n3. Leave a wide border."))
        #expect(!changes.source.contains("shaft-change:removed"))
        try expectBothVersions(changes.source, before: before, after: after)
    }

    @Test func footnoteTextEditIsMarkedInTheNoteAndLeavesItsReferenceAlone() throws {
        let before = "Mint spreads fast[^mint].\n\n[^mint]: Use a clay pot.\n"
        let after = "Mint spreads fast[^mint].\n\n[^mint]: Use a stone pot.\n"
        let changes = try marked(before, after)
        #expect(changes.source.hasPrefix("Mint spreads fast[¹](shaft-footnote:1).\n"))
        #expect(changes.source.contains("1. Use a [~~clay~~](shaft-change:removed)[~~stone~~](shaft-change:added) pot."))
        #expect(changes.count == 1)
        try expectBothVersions(changes.source, before: before, after: after)
    }

    // Count structural pipes independently of the block parser. The fixtures have outer pipes.
    private func expectTable(_ source: String, rows: Int, columns: Int,
                             sourceLocation: SourceLocation = #_sourceLocation) {
        let lines = source.split(separator: "\n")
        #expect(lines.count == rows + 2, sourceLocation: sourceLocation)
        for line in lines {
            #expect(line.first == "|" && line.last == "|", sourceLocation: sourceLocation)
            var separators = 0
            var escaped = false
            for character in line {
                if character == "|" && !escaped { separators += 1 }
                escaped = character == "\\" && !escaped
            }
            #expect(separators == columns + 1, "Bad table width: \(line)", sourceLocation: sourceLocation)
        }
    }

    @Test func tableCellEditKeepsEscapedPipeAndEmptyCellInTheirColumns() throws {
        let before = "| Bed | Crop | Note |\n| --- | --- | --- |\n| East | Mint \\| sage | |\n"
        let after = "| Bed | Crop | Note |\n| --- | --- | --- |\n| East | Mint \\| thyme | |\n"
        let changes = try marked(before, after)
        expectTable(changes.source, rows: 1, columns: 3)
        #expect(changes.source.contains(#"Mint \| "#))
        #expect(try markedText(in: changes.source, kind: .removed) == "sage")
        #expect(try markedText(in: changes.source, kind: .added) == "thyme")
        #expect(changes.count == 1)
        try expectBothVersions(changes.source, before: before, after: after)
    }

    @Test(arguments: [true, false])
    func tableRowInsertionOrRemovalKeepsEveryRowAtTheHeaderWidth(_ inserting: Bool) throws {
        let header = "| Bed | Crop |\n| --- | --- |\n"
        let short = header + "| East | Sage |\n| West | Mint |\n"
        let long = header + "| East | Sage |\n| South | Thyme |\n| West | Mint |\n"
        let (before, after) = inserting ? (short, long) : (long, short)
        let changes = try marked(before, after)
        expectTable(changes.source, rows: 3, columns: 2)
        #expect(compact(try markedText(in: changes.source, kind: inserting ? .added : .removed)) == "SouthThyme")
        #expect(changes.count == 1)
        try expectBothVersions(changes.source, before: before, after: after)
    }

    @Test func addedMiddleTableColumnKeepsHeaderDelimiterAndRowsAligned() throws {
        let before = "| Bed | Crop |\n| --- | --- |\n| East | Sage |\n| West | Mint |\n"
        let after = "| Bed | Water | Crop |\n| --- | --- | --- |\n| East | Daily | Sage |\n| West | | Mint |\n"
        let changes = try marked(before, after)
        expectTable(changes.source, rows: 2, columns: 3)
        #expect(compact(try markedText(in: changes.source, kind: .added)) == "WaterDaily")
        #expect(changes.count == 1)
        try expectBothVersions(changes.source, before: before, after: after)
    }

    @Test func insertingAnEmptyTableRowStillReportsTheVisibleChange() throws {
        let before = "| Bed | Crop |\n| --- | --- |\n| East | Sage |\n"
        let after = before + "| | |\n"
        let changes = try marked(before, after)
        expectTable(changes.source, rows: 2, columns: 2)
        #expect(changes.count == 1)
        #expect(changes.source.contains("shaft-change:note") || changes.unseen)
    }

    @Test func editedCodeUsesOneDiffFenceLongEnoughForEmbeddedBackticks() throws {
        let before = "````text\noven: warm\n```\ntray: rye\n````\n"
        let after = "````text\noven: warm\n```\ntray: oat\n````\n"
        let changes = try marked(before, after)
        let lines = changes.source.split(separator: "\n")
        let opening = try #require(lines.first)
        let fence = String(opening.prefix { $0 == "`" })
        #expect(fence.count > 3)
        #expect(opening == fence + "diff")
        #expect(lines.last == Substring(fence))
        #expect(lines.contains(" ```"))
        #expect(lines.contains("-tray: rye"))
        #expect(lines.contains("+tray: oat"))
        #expect(!changes.source.contains("shaft-change:"))
        #expect(changes.count == 1)
    }

    @Test func fullReplacementInsideOneFenceStillUsesOneDiffFence() throws {
        let changes = try marked("```\nrye\n```\n", "```\nmint\n```\n")
        #expect(changes.source.split(separator: "\n").filter { $0.hasSuffix("diff") }.count == 1)
        #expect(changes.source.contains("\n-rye\n+mint\n"))
        #expect(changes.count == 1)
    }

    @Test func editedHTMLBlockBecomesALineDiff() throws {
        let before = "<div>\nVillage bakery opens at dawn.\n</div>\n"
        let after = "<div>\nVillage bakery opens at noon.\n</div>\n"
        let changes = try marked(before, after)
        #expect(changes.source.hasPrefix("```diff\n"))
        #expect(changes.source.hasSuffix("\n```\n"))
        #expect(changes.source.contains("\n-Village bakery opens at dawn.\n+Village bakery opens at noon.\n"))
        #expect(!changes.source.contains("shaft-change:"))
        #expect(changes.count == 1)
    }

    @Test func imageReplacementUsesGoneAndNoteAndKeepsTheOtherImageVerbatim() throws {
        let oldImage = "![Old oven](https://bakery.example/old.png)"
        let newImage = "![New oven](https://bakery.example/new.png)"
        let keptImage = "![Cooling rack](https://bakery.example/rack.png \"Rack\")"
        let tail = "\n\nThe trays cool beside the window.\n\n" + keptImage + "\n"
        let changes = try marked(oldImage + tail, newImage + tail)
        #expect(try markedText(in: changes.source, kind: .gone) == "Image removed: Old oven")
        #expect(try markedText(in: changes.source, kind: .note) == "Image added: New oven")
        #expect(changes.source.utf8.suffix(keptImage.utf8.count + 1).elementsEqual((keptImage + "\n").utf8))
        let parsed = try parse(changes.source)
        #expect(parsed.runs.compactMap { $0.imageURL?.absoluteString } ==
                ["https://bakery.example/new.png", "https://bakery.example/rack.png"])
    }

    @Test(arguments: [true, false])
    func insertedAndRemovedDividersUseTheSuppliedLabels(_ inserting: Bool) throws {
        let short = "Rye cools.\n\nOat rises.\n"
        let long = "Rye cools.\n\n---\n\nOat rises.\n"
        let changes = try marked(inserting ? short : long, inserting ? long : short)
        #expect(changes.count == 1)
        #expect(changes.source.contains("\n---\n") == inserting)
        #expect(try markedText(in: changes.source, kind: inserting ? .note : .gone) ==
                (inserting ? "Divider added" : "Divider removed"))
    }

    @Test(arguments: [
        ["The rye cools by the window.\n", "The rye cools\nby the window.\n"],
        ["The label reads *a*.\n", "The label reads _a_.\n"],
        ["Rye cools.\n\nOat rises.\n", "Rye cools.\n\n\nOat rises.\n"],
        ["Rye cools.\n\n[oven]: https://bakery.example/old\n", "Rye cools.\n\n[oven]: https://bakery.example/new\n"],
    ])
    func invisibleEditsSetUnseenWithoutMarks(_ versions: [String]) throws {
        let changes = try marked(versions[0], versions[1])
        #expect(changes.count == 0)
        #expect(changes.unseen)
        #expect(!changes.source.contains("shaft-change:"))
        try expectBothVersions(changes.source, before: versions[0], after: versions[1])
    }

    @Test func trailingBlankLineEditRemainsUnseenAlongsideAWordChange() throws {
        let changes = try marked("The bakery sells rye at dawn.\n", "The bakery sells oat at dawn.\n\n")
        #expect(changes.count == 1)
        #expect(changes.unseen)
    }

    @Test func identicalInputHasZeroChangesAndIsNotUnseen() throws {
        let source = "The bakery opens at dawn.\n"
        let changes = try marked(source, source)
        #expect(changes.source == source)
        #expect(changes.count == 0)
        #expect(!changes.unseen)
    }

    @Test func quoteParagraphsStayInTheirQuoteAcrossAnEdit() throws {
        let before = "> The oven warms slowly.\n>\n> The tray holds rye at dawn.\n"
        let after = "> The oven warms slowly.\n>\n> The tray holds oat at dawn.\n"
        let changes = try marked(before, after)
        #expect(changes.source.hasPrefix("> The oven warms slowly.\n>\n> The tray holds "))
        #expect(changes.source.contains("[~~oat~~](shaft-change:added)"))
        #expect(changes.count == 1)
        try expectBothVersions(changes.source, before: before, after: after)
    }

    @Test func editedSetextHeadingStillRendersAsAHeading() throws {
        let before = "Village oven schedule\n---------------------\n"
        let after = "Village garden schedule\n-----------------------\n"
        let changes = try marked(before, after)
        let parsed = try parse(changes.source)
        #expect(parsed.runs.allSatisfy { run in
            guard let block = run.presentationIntent?.components.first,
                  case .header(level: 2) = block.kind else { return false }
            return true
        })
        #expect(try markedText(in: changes.source, kind: .added) == "garden")
        #expect(changes.count == 1)
        try expectBothVersions(changes.source, before: before, after: after)
    }

    @Test func crlfInputKeepsParagraphBoundariesAndWordOffsets() throws {
        let unchanged = "The bakery opens\r\nat dawn."
        let before = unchanged + "\r\n\r\nThe tray holds rye at noon.\r\n"
        let after = unchanged + "\r\n\r\nThe tray holds oat at noon.\r\n"
        let changes = try marked(before, after)
        #expect(changes.source.hasPrefix("The bakery opens\nat dawn.\n\n"))
        #expect(changes.count == 1)
        #expect(changes.source.contains("[~~rye~~](shaft-change:removed)[~~oat~~](shaft-change:added)"))
        try expectBothVersions(changes.source, before: before, after: after)
    }

    /// Bug (review, 2026-12-30): a `>` in code was taken for a quote, so adding or removing one showed no change.
    @Test func quoteSignInsideCodeIsPartOfTheCode() throws {
        let changes = try marked("```text\n> warm\n```\n", "```text\nwarm\n```\n")
        #expect(changes.source.contains("\n-> warm\n+warm\n"))
        #expect(changes.count == 1)
    }

    /// Bug (review, 2026-12-30): every reference compared equal, so one that cites another note looked unchanged.
    @Test func referenceThatCitesAnotherNoteIsMarked() throws {
        let notes = "\n\n[^a]: Clay pot ledger.\n[^b]: Seed box ledger.\n"
        let before = "Sage is slow[^a]. Mint is fast[^b]. Thyme is slow[^a]." + notes
        let after = "Sage is slow[^a]. Mint is fast[^b]. Thyme is slow[^b]." + notes
        let changes = try marked(before, after)
        #expect(changes.count == 1)
        #expect(try markedText(in: changes.source, kind: .removed) == "¹")
        #expect(try markedText(in: changes.source, kind: .added) == "²")
        try expectBothVersions(changes.source, before: before, after: after)
    }

    /// Bug (review, 2026-12-30): a removed item took a number, so those after it were drawn with the wrong one.
    @Test func itemsAfterARemovedOneKeepTheirNumbers() throws {
        let before = "1. Warm the oven.\n2. Rest the dough.\n3. Slide in the tray.\n4. Open the window.\n"
        for after in ["1. Warm the oven.\n2. Slide in the tray.\n3. Open the window.\n",
                      "1. Warm the oven.\n1. Slide in the tray.\n1. Open the window.\n"] {
            let changes = try marked(before, after)
            #expect(changes.source.hasPrefix(
                "1. Warm the oven.\n- [~~Rest the dough.~~](shaft-change:removed)\n2. Slide in the tray.\n"))
            #expect(changes.count == 1)
            try expectBothVersions(changes.source, before: before, after: after)
        }
    }

    /// Bug (review, 2026-12-30): text that starts like a link definition was copied to every page as one.
    @Test func textThatOnlyLooksLikeALinkDefinitionIsDrawnOnce() {
        let line = "[Status]: waiting for the spring rain"
        let pages = DocumentChanges.pages(line + "\n\nThe oven warms.\n\nThe tray cools.\n", length: 10)
        #expect(pages.count > 1)
        #expect(pages.filter { $0.contains(line) }.count == 1)
    }

    /// Bug (review, 2026-12-30): short rows were filled to the header's width with no bound, 100 million cells here.
    @Test func veryWideTableWithShortRowsIsComparedAsLines() throws {
        let wide = "|" + String(repeating: "a|", count: 5_000) + "\n|" + String(repeating: "-|", count: 5_000) + "\n"
        let rows = String(repeating: "|x|\n", count: 1_000)
        let blocks = MarkdownBlock.parse(wide + rows)
        #expect(blocks.count == 1)
        #expect(blocks.first?.kind == .opaque)
    }

    private struct Generator {
        private var state: UInt64 = 0xD4B8_7E21_631C_9F05

        mutating func index(under bound: Int) -> Int {
            state = state &* 6_364_136_223_846_793_005 &+ 1_442_695_040_888_963_407
            return Int((state >> 32) % UInt64(bound))
        }
    }

    @Test func fixedSeedEditsResolveBackToBothRenderedDocuments() throws {
        let pool = [
            "The bakery sells **rye** at dawn.",
            "The bakery sells **oat** at noon.",
            "## Village garden plan",
            "> Save the warm tray.\n>\n> Wait until dawn.",
            "- Sow the mint.\n  - Cover the pot.\n- Water the sage.",
            "1. Warm the oven.\n2. Slide in the tray.",
            "| Bed | Crop |\n| --- | --- |\n| East | Sage |",
            "Take the `clay tray` to the *south* bed.",
            "Read the [seed plan](https://garden.example/spring) before planting.",
            "Keep the west bed empty until the first rain.",
        ]
        var random = Generator()
        for trial in 0..<120 {
            let old = (0..<(3 + random.index(under: 6))).map { _ in pool[random.index(under: pool.count)] }
            var new = old
            for _ in 0..<(1 + random.index(under: 5)) {
                let block = pool[random.index(under: pool.count)]
                switch new.isEmpty ? 0 : random.index(under: 4) {
                case 0: new.insert(block, at: random.index(under: new.count + 1))
                case 1: new.remove(at: random.index(under: new.count))
                case 2: new[random.index(under: new.count)] = block
                default: new.swapAt(random.index(under: new.count), random.index(under: new.count))
                }
            }
            let before = old.joined(separator: "\n\n")
            let after = new.joined(separator: "\n\n")
            let changes = DocumentChanges.marked(before: AgentMarkdown.normalized(before),
                                                 after: AgentMarkdown.normalized(after), labels: Self.labels)
            let context: Comment = "Trial \(trial)\nBefore:\n\(before)\nAfter:\n\(after)"
            #expect(changes != nil, context)
            if let changes {
                try expectBothVersions(changes.source, before: before, after: after, context: context)
            }
        }
    }

    @Test func threeThousandParagraphsWithThreeHundredEditsStayLocalAndFinishUnderTenSeconds() throws {
        let before = (0..<3_000).map { "The village bakery cools rye on tray \($0)." }.joined(separator: "\n\n")
        let after = (0..<3_000).map { index in
            let grain = index.isMultiple(of: 10) ? "oat" : "rye"
            return "The village bakery cools \(grain) on tray \(index)."
        }.joined(separator: "\n\n")
        let start = ContinuousClock.now
        let changes = try marked(before, after)
        #expect(start.duration(to: .now) < .seconds(10))
        #expect(changes.count == 300)
        #expect(!changes.unseen)
        try expectBothVersions(changes.source, before: before, after: after)
    }

    @Test func fullRewriteOfFifteenHundredParagraphsFinishesUnderTenSecondsAndResolvesBothWays() throws {
        let before = (0..<1_500).map { "Rye\($0) cools." }.joined(separator: "\n\n")
        let after = (0..<1_500).map { "Mint\($0) sprouts." }.joined(separator: "\n\n")
        let start = ContinuousClock.now
        let changes = try marked(before, after)
        #expect(start.duration(to: .now) < .seconds(10))
        #expect(changes.count > 0)
        #expect(!changes.unseen)
        try expectBothVersions(changes.source, before: before, after: after)
    }

    @Test func shortPageReturnsTheOriginalBytes() {
        let source = "The village bakery opens.\r\n\r\n- Bring a tray.\r\n"
        let pages = DocumentChanges.pages(source, length: 200)
        #expect(pages.count == 1)
        #expect(pages.first?.utf8.elementsEqual(source.utf8) == true)
    }

    @Test func leadingLinkDefinitionDoesNotCreateAnEmptyPage() throws {
        let definition = "[seeds]: https://garden.example/spring-ledger"
        let paragraph = "Read the [seed ledger][seeds] before sowing the south bed."
        let pages = DocumentChanges.pages(definition + "\n\n" + paragraph + "\n", length: 35)
        #expect(pages.count == 1)
        let page = try #require(pages.last)
        let parsed = try parse(page)
        #expect(parsed.runs.contains { $0.link?.absoluteString == "https://garden.example/spring-ledger" })
    }

    @Test func longPagesKeepWholeListsTablesAndFencesAndCopyLinkDefinitions() throws {
        let target = "https://garden.example/seeds"
        let definition = "[seeds]: \(target)"
        let first = "The garden follows the [seed ledger][seeds] by the old bakery."
        let list = "- Carry the filled basket to the garden plot.\n\n"
            + "  - Keep the covered mint pot upright.\n"
            + "  - Bring the spare tray for the south bed.\n- Count the stored pots."
        let table = "| Bed | Crop |\n| --- | --- |\n"
            + "| East | Broad-leaved sage |\n| West | Spearmint to dry at the bakery |\n| South | Thyme |"
        let fence = "```text\ntray: clay\n\nplot: shaded\n- This line belongs to the code fence.\n```"
        let last = "The [seed ledger][seeds] stays beside the south gate."
        let blocks = [first, list, table, fence, last]
        let source = blocks.joined(separator: "\n\n") + "\n\n" + definition + "\n"
        let pages = DocumentChanges.pages(source, length: 60)
        #expect(pages.count > 1)
        for block in [list, table, fence] {
            #expect(pages.filter { $0.contains(block) }.count == 1)
        }
        var bodyPages: [String] = []
        for page in pages {
            #expect(page.split(separator: "\n").contains(Substring(definition)))
            let parsed = try parse(page)
            if page.contains("[seed ledger][seeds]") {
                #expect(parsed.runs.contains { $0.link?.absoluteString == target })
            }
            let body = page.components(separatedBy: "\n").filter { $0 != definition }.joined(separator: "\n")
            bodyPages.append(body.trimmingCharacters(in: .newlines))
        }
        #expect(bodyPages.joined(separator: "\n\n") == blocks.joined(separator: "\n\n"))
    }

    @Test func wordDiffStepsRestoreOffsetsAfterTrimmingBothEnds() throws {
        let before = ["Village", "bakery", "rye", "flour", "at", "dawn"]
        let after = ["Village", "bakery", "oat", "bran", "mix", "at", "dawn"]
        let steps = try #require(WordDiff.steps(from: before, to: after, limit: 3))
        #expect(steps.removed == Set([2, 3]))
        #expect(steps.added == Set([2, 3, 4]))
    }

    @Test func fiveThousandWordParagraphKeepsSingleWordDiff() throws {
        let before = (0..<5_000).map { "seed\($0)" }
        var after = before
        after[2_500] = "mint"
        let steps = try #require(WordDiff.steps(from: before, to: after, limit: 1))
        #expect(steps.removed == Set([2_500]))
        #expect(steps.added == Set([2_500]))
        let oldParagraph = before.joined(separator: " ")
        let newParagraph = after.joined(separator: " ")
        let runs = WordDiff.runs(before: oldParagraph, after: newParagraph)
        #expect(runs.filter { $0.kind != .same } == [.init(.removed, "seed2500"), .init(.added, "mint")])
        let changes = try marked(oldParagraph, newParagraph)
        #expect(changes.count == 1)
        #expect(changes.source.contains("seed2499 [~~seed2500~~](shaft-change:removed)[~~mint~~](shaft-change:added) seed2501"))
    }

    @Test func aNestedListsNewFirstNumberIsToldBesideAnotherChange() throws {
        let changes = try marked("- Garden\n\n  3. Water the sage.\n\nThe gate is red.\n",
                                 "- Garden\n\n  7. Water the sage.\n\nThe gate is blue.\n")
        #expect(changes.count == 1)
        #expect(changes.unseen)
    }

    @Test func aHeadingEndsTheListAboveItWhenNumbersAreWritten() throws {
        let before = "1. Sow the rye.\n# Bakery\n1. Light the oven.\n1. Sift the flour.\n1. Knead the dough.\n"
        let after = "1. Sow the rye.\n# Bakery\n1. Light the oven.\n1. Knead the dough.\n"
        let changes = try marked(before, after)
        #expect(changes.source.contains("\n2. Knead the dough."))
        try expectBothVersions(changes.source, before: before, after: after)
    }

    @Test func anotherDelimiterBeginsAnotherList() {
        let blocks = MarkdownBlock.parse("1. Rye\n2. Oats\n1) Mint\n2) Sage\n")
        #expect(blocks.map(\.drawn) == [1, 2, 1, 2])
        #expect(blocks.map(\.starts) == [true, false, true, false])
    }

    @Test func anItemAfterAnotherItemsSecondParagraphIsAnItem() throws {
        let before = "1. The bakery\n\n   The door is red.\n2. The garden\n"
        let after = "1. The bakery\n\n   The door is blue.\n2. The garden\n"
        #expect(MarkdownBlock.parse(before).map(\.isItem) == [true, false, true])
        let changes = try marked(before, after)
        #expect(changes.count == 1)
        #expect(!changes.unseen)
        try expectBothVersions(changes.source, before: before, after: after)
    }

    @Test func aNumberInsideAnItemsOwnParagraphIsNoItem() {
        let blocks = MarkdownBlock.parse("- The oven holds\n  12. No more.\n- The garden\n")
        #expect(blocks.count == 2)
    }

    @Test func aSpaceChangedAwayFromAMarkedWordIsTold() throws {
        let changes = try marked("The  gate is red.\n", "The gate is blue.\n")
        #expect(changes.count == 1)
        #expect(changes.unseen)
    }

    @Test func aQuotePartedInTwoIsToldBesideAnotherChange() throws {
        let changes = try marked("> The gate\n>\n> The door is red.\n", "> The gate\n\n> The door is blue.\n")
        #expect(changes.count == 1)
        #expect(changes.unseen)
    }

    @Test func aWiderNumberTakesItsChildrenAlong() throws {
        let before = "9. Sow the rye.\n1. Move the tray.\n1. Gather the mint.\n   - Use the basket.\n"
        let after = "9. Sow the rye.\n1. Gather the mint.\n   - Use the basket.\n"
        let changes = try marked(before, after)
        #expect(changes.source.hasSuffix("\n10. Gather the mint.\n    - Use the basket.\n"))
        #expect(!changes.unseen)
        let child = try #require(try parse(changes.source).runs.last)
        let depth = child.presentationIntent?.components.count {
            if case .listItem = $0.kind { true } else { false }
        }
        #expect(depth == 2)
    }

    @Test func notesThatSayTheSameKeepTheirOwnReferences() throws {
        let before = "The rye[^a] and the oats[^b] are red.\n\n[^a]: From the ledger.\n[^b]: From the ledger.\n"
        let same = AgentMarkdown.normalized(before)
        let changes = try marked(before, before.replacingOccurrences(of: "red", with: "ripe"))
        #expect(changes.count == 1)
        #expect(!changes.unseen)
        #expect(DocumentChanges.marked(before: same, after: same, labels: Self.labels)?.count == 0)
    }

    @Test func blocksAroundAChangedFenceStayApartWhenReadBack() throws {
        let before = "The bakery\n```\noven red\n```\n2. The garden\n"
        let after = "The bakery\n```\noven blue\n```\nThe garden\n"
        let changes = try marked(before, after)
        #expect(changes.source.contains("-oven red\n+oven blue"))
        #expect(changes.source.contains(Self.labels.restyled))
    }

    @Test func aSentenceMostlyRewrittenIsShownWholeAndItsNeighborsAreNot() throws {
        let before = "The garden is quiet. Mint grows beside the south wall there. The gate is red.\n"
        let after = "The garden is quiet. We planted tall sage along every path. The gate is blue.\n"
        let changes = try marked(before, after)
        #expect(changes.source == "The garden is quiet. [~~Mint grows beside the south wall there.~~](shaft-change:removed) "
            + "[~~We planted tall sage along every path.~~](shaft-change:added) "
            + "The gate is [~~red~~](shaft-change:removed)[~~blue~~](shaft-change:added).\n")
        #expect(changes.count == 2)
        try expectBothVersions(changes.source, before: before, after: after)
    }

    /// Bug (2026-12-31): words changed in a row in a long sentence were marked in turns, old, new, old, new.
    @Test func sentencesWithWordsChangedInARowAreShownWholeOneAfterTheOther() throws {
        let old = ["Every day the baker walks past the red gate, then slowly sweeps clean floors beside the old wall.",
                   "The garden is quiet.",
                   "Il cancello vicino al giardino era chiuso presto perché il vento soffiava forte."]
        let new = ["Every day the baker walks past the red gate, gently washes tables beside the old wall.",
                   "The garden is quiet.",
                   "Il cancello vicino al giardino resta aperto fino a tardi perché il vento soffiava forte."]
        let before = old.joined(separator: " ") + "\n", after = new.joined(separator: " ") + "\n"
        let changes = try marked(before, after)
        #expect(changes.source == "[~~\(old[0])~~](shaft-change:removed) [~~\(new[0])~~](shaft-change:added) \(old[1]) "
            + "[~~\(old[2])~~](shaft-change:removed) [~~\(new[2])~~](shaft-change:added)\n")
        #expect(changes.count == 2)
        try expectBothVersions(changes.source, before: before, after: after)
    }

    @Test func elidedWordsAreOneChangeAndAKeptHyphenIsNone() throws {
        let elided = try marked("Abbiamo discusso l'esempio di ieri.\n", "Abbiamo discusso un'ipotesi di ieri.\n")
        #expect(elided.source.contains("[~~l'esempio~~](shaft-change:removed)[~~un'ipotesi~~](shaft-change:added)"))
        let hyphen = try marked("We bake fresh-milled rye.\n", "We bake - rye.\n")
        #expect(!hyphen.source.contains("shaft-change:added"))
    }

    /// The words kept do not meet where the second sentence starts: each is still shown against its own.
    @Test func asManySentencesOnBothSidesAreShownInPairs() throws {
        let before = "Oven, oat is hot, a baker rye mint garden oat blue! The **red** gate by the garden stays open all day.\n"
        let after = "Oven, oat gate the oven, a wall rye baker by garden. A **blue** gate near the garden stays open at night.\n"
        let changes = try marked(before, after)
        #expect(changes.count == 2)
        let first = try #require(changes.source.range(of: "by garden."))
        let second = try #require(changes.source.range(of: "gate by the garden"))
        #expect(first.upperBound < second.lowerBound)
        try expectBothVersions(changes.source, before: before, after: after)
    }

    @Test func aRewrittenSentenceKeepsItsLinkItsBoldAndItsNote() throws {
        let note = "\n\n[^1]: From the ledger.\n"
        let before = "Read the [seed ledger](https://garden.example/seeds) before **dawn** comes.[^1] The gate is red." + note
        let after = "Ask our **baker** for [every list](https://garden.example/lists) you need.[^1] The gate is red." + note
        let changes = try marked(before, after)
        #expect(changes.count == 1)
        #expect(changes.source.contains("The gate is red."))
        let marks = try parse(changes.source).runs.compactMap { DocumentChanges.mark(in: $0.link)?.target }
        #expect(marks.contains("https://garden.example/seeds"))
        #expect(marks.contains("https://garden.example/lists"))
        try expectBothVersions(changes.source, before: before, after: after)
    }

    @Test func aMarkMayBeginOrEndWithASpaceThatDoesNotBreak() throws {
        let before = "The gate\u{00A0}is red.\n", after = "The gate\u{00A0}and wall\u{00A0}is red.\n"
        let changes = try marked(before, after)
        #expect(changes.count == 1)
        #expect(try !String(parse(changes.source).characters).contains("~~"))
        try expectBothVersions(changes.source, before: before, after: after)
    }

    @Test func aSpaceAfterAMarkThatFollowsALineBreakIsNotDropped() throws {
        let changes = try marked("The oven is hot  \nred gate stays open.\n", "The oven is hot  \nblue gate stays open.\n")
        #expect(changes.source.contains("<br>\u{200B}[~~red~~]"))
    }

    @Test func aRemovedFirstChildStandsBesideItsSiblings() throws {
        let changes = try marked("- Garden\n    - Sage\n    - Mint\n", "- Garden\n    - Mint\n")
        #expect(changes.source.contains("\n    - [~~Sage~~](shaft-change:removed)\n    - Mint"))
    }

    @Test func aQuoteWrittenTwoWaysStaysOneQuote() throws {
        let changes = try marked("> The gate.\n>\n>The door.\n>\n> The wall.\n", "> The gate.\n>\n> The wall.\n")
        let quotes = Set(try parse(changes.source).runs.compactMap { run in
            run.presentationIntent?.components.last { $0.kind == .blockQuote }?.identity
        })
        #expect(quotes.count == 1)
    }

    private func isCode(_ word: String, in source: String) throws -> Bool {
        let parsed = try parse(source)
        let run = try #require(parsed.runs.first { String(parsed[$0.range].characters).contains(word) })
        return run.presentationIntent?.components.contains { if case .codeBlock = $0.kind { true } else { false } } ?? false
    }

    @Test func anItemWithALongNumberDoesNotTurnIntoCode() throws {
        let changes = try marked("1. Sage\n1. Mint\n10000. Rye\n", "1. Sage\n10000. Rye\n")
        #expect(try !isCode("Rye", in: changes.source))
    }

    @Test func aRemovedItemBelowAQuoteDoesNotTakeItsSibling() throws {
        let changes = try marked("- Garden\n  > Quiet\n\n    - Mint\n    - Sage\n", "- Garden\n  > Quiet\n\n    - Sage\n")
        #expect(changes.source.contains("\n    - [~~Mint~~](shaft-change:removed)\n"))
    }

    @Test func aQuoteInsideAQuotedListLeavesItsNumbers() {
        let blocks = MarkdownBlock.parse("> 1. Sage\n>    > Quiet\n> 1. Mint")
        #expect(blocks.last?.drawn == 2)
        #expect(blocks.last?.starts == false)
    }

    @Test func aBreakWrittenAsCodeIsLeftAsItIs() throws {
        let changes = try marked("The `<br>[~~` gate is red.\n", "The `<br>[~~` gate is blue.\n")
        #expect(changes.source.contains("`<br>[~~`"))
        #expect(!changes.source.contains("\u{200B}"))
    }

    @Test func aSpaceThatDoesNotBreakStaysOneBetweenRewrittenSentences() throws {
        let changes = try marked("We sell dark rye.\u{00A0}Mint grows here now. The gate stays open.\n",
                                 "They bake sweet oats.\u{00A0}Sage fills each pot. The gate stays open.\n")
        #expect(changes.source.contains("(shaft-change:added)\u{00A0}["))
    }

    @Test func whatStandsInAnItemMovesWithItsNumber() throws {
        let wider = try marked("99. Rye\n1. Oats\n10. Beds\n    - Mint\n    - Sage\n", "99. Rye\n10. Beds\n    - Sage\n")
        #expect(wider.source.contains("\n100. Beds\n     - [~~Mint~~](shaft-change:removed)\n     - Sage"))
        let narrower = try marked("1. Sage\n1. Mint\n10000000. Rye\n\n          More\n", "1. Sage\n10000000. Rye\n\n          More\n")
        #expect(try !isCode("More", in: narrower.source))
        let tabbed = try marked("1. Sage\n1. Mint\n10000.\tRye\n", "1. Sage\n10000.\tRye\n")
        #expect(try !isCode("Rye", in: tabbed.source))
    }

    /// Bug (review, 2026-12-30): a pattern the system refuses stopped the app when a version was opened.
    @Test func everyKindOfItemIsRead() {
        let items = MarkdownBlock.parse("- Sage\n*   Mint\n+\n1. [x] Rye\n2)\tOats\n").filter(\.isItem)
        #expect(items.map(\.marker) == ["- ", "*   ", "+ ", "1. [x] ", "2)\t"])
        #expect(items.map(\.content) == ["Sage", "Mint", "", "Rye", "Oats"])
    }

    /// Bug (review, 2026-12-30): columns gone and rows come make a table far larger than either: 22 s and 2.4 GB.
    @Test func twoTablesTooLargeTogetherAreComparedAsLines() throws {
        let wide = "|" + (0..<1_000).map { " bed\($0) |" }.joined() + "\n|" + String(repeating: " --- |", count: 1_000) + "\n"
        let long = "| Plant |\n| --- |\n" + (0..<1_000).map { "| seed\($0) |\n" }.joined()
        let start = ContinuousClock.now
        let changes = try marked(wide, long)
        #expect(changes.source.hasPrefix("```diff\n") && changes.count == 1)
        #expect(changes.source.utf8.count < 100_000)
        #expect(ContinuousClock.now - start < .seconds(5))
    }

    @Test func aSpaceThatBecomesAHyphenIsOneChange() throws {
        let changes = try marked("Plant the red blue tulips.", "Plant the red-blue tulips.")
        #expect(changes.count == 1 && !changes.unseen)
    }

    @Test func aParagraphRemovedBetweenTwoListsLeavesTheNumbersAsTheyAreDrawn() throws {
        let changes = try marked("1. Sage\n\nWater them.\n\n1. Mint\n1. Rye\n", "1. Sage\n1. Mint\n1. Rye\n")
        #expect(changes.source.contains("](shaft-change:removed)\n\n2. Mint\n1. Rye"))
    }

    @Test func linkDefinitionsStayOutOfAFenceThatIsNeverClosed() throws {
        let text = "[bed]: https://garden.example/bed\n\n" + String(repeating: "Water the [bed] at dawn.\n\n", count: 20)
        let source = text + "```\nrake\n"
        let pages = DocumentChanges.pages(source, length: 200)
        #expect(pages.count > 1)
        for page in pages { #expect(try !String(parse(page).characters).contains("garden.example")) }
        let changes = try marked(source, source.replacingOccurrences(of: "at dawn.\n\n```", with: "at dusk.\n\n```"))
        #expect(changes.count == 1)
    }

    @Test func codeKeepsTheSpacesAtItsEnds() throws {
        let changes = try marked("Type `  a  ` now, today.", "Type `  a  ` now, tonight.")
        #expect(changes.source.hasPrefix("Type `  a  ` now, "))
    }

    /// Foundation tells no style inside a link: an edit elsewhere in the paragraph dropped them.
    @Test func aLinkKeepsItsStylesWhenItsParagraphChanges() throws {
        let link = "[the **oven** and `tray`](https://garden.example/oven)"
        let changes = try marked("Read \(link) today.", "Read \(link) tonight.")
        #expect(changes.source.hasPrefix("Read [the **oven** and `tray`](<https://garden.example/oven>) "))
        let bold = try marked("Read [the oven](https://garden.example/oven) now.", "Read [the **oven**](https://garden.example/oven) now.")
        #expect(bold.count == 1)
    }

    @Test func aDividerThatComesOrGoesIsDrawn() throws {
        #expect(try marked("Sage.\n\nMint.\n", "Sage.\n\n---\n\nMint.\n").count == 1)
        #expect(try marked("Sage.\n\n---\n\nMint.\n", "Sage.\n\nMint.\n").count == 1)
    }

    @Test(arguments: ["3. ", "- ", "# ", "> ", "* "])
    func aCellThatStartsAsAListWouldIsText(_ start: String) throws {
        let table = "| Bed | Plant |\n| --- | --- |\n| North | \(start)the *old* mint |\n"
        let changes = try marked(table, table.replacingOccurrences(of: "mint", with: "sage"))
        #expect(changes.source.contains("the *old* [~~mint~~](shaft-change:removed)[~~sage~~](shaft-change:added) |"))
        #expect(try marked("Text.\n", "Text.\n\n" + table).count == 1)
    }
}
