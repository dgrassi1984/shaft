import CoreGraphics
import Foundation
import Testing

/// 💬 Comment floats under a selection in a web page (an artifact, the document pop out's editor): the page reports where
/// the selection ends as [x, y, w, h] in its visible viewport's points, and the app draws the button there.
struct SelectionCommentTests {
    @Test func theCommentAndMicrophoneFitTogetherAtTheRightEdge() {
        let end = CGRect(x: 192, y: 150, width: 5, height: 18)
        let bounds = CGSize(width: 200, height: 200)
        #expect(SelectionCommentButton.origin(at: end, size: CGSize(width: 96, height: 28), in: bounds)
                == CGPoint(x: 104, y: 172))
        #expect(SelectionCommentButton.origin(at: end, size: CGSize(width: 128, height: 28), in: bounds)
                == CGPoint(x: 72, y: 172))
    }

    @Test func theSelectionEndIsReadAtTheWebViewsZoom() {
        #expect(PageSelection.end([10, 20, 0, 18], zoom: 1) == CGRect(x: 10, y: 20, width: 0, height: 18))
        // a zoomed artifact (ArtifactZoom sets pageZoom) draws CSS pixels larger: the button follows the text
        #expect(PageSelection.end([10, 20, 4, 18], zoom: 1.5) == CGRect(x: 15, y: 30, width: 6, height: 27))
    }

    @Test func anOlderPageOrABadRectangleFloatsNothing() {
        #expect(PageSelection.end(nil, zoom: 1) == nil)                     // an older supervisor or editor sends none
        #expect(PageSelection.end([1, 2, 3], zoom: 1) == nil)
        #expect(PageSelection.end([1, 2, -3, 4], zoom: 1) == nil)
        #expect(PageSelection.end([.nan, 2, 3, 4], zoom: 1) == nil)
        #expect(PageSelection.numbers([1, 2, 3, 4] as [NSNumber]) == [1, 2, 3, 4])
        #expect(PageSelection.numbers(["1", "2", "3", "4"]) == nil)
        #expect(PageSelection.numbers(nil) == nil)
    }
}
