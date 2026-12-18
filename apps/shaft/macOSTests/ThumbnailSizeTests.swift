import CoreGraphics
import Testing

@MainActor
struct ThumbnailSizeTests {
    /// The bug: a portrait screenshot sat in a 220-point square, and a tap on the margins beside it opened nothing.
    @Test func aPortraitPictureHasNoMarginsBesideIt() {
        let size = AttachmentLoader.thumbnailSize(width: 1170, height: 2094, side: 220)
        #expect(size.height == 220)
        #expect(abs(size.width - 220 * 1170 / 2094) < 0.01)
    }

    @Test func aLandscapePictureHasNoneAboveIt() {
        let size = AttachmentLoader.thumbnailSize(width: 320, height: 200, side: 220)
        #expect(size == CGSize(width: 220, height: 137.5))
    }

    @Test func aSliverStaysWideEnoughToTap() {
        #expect(AttachmentLoader.thumbnailSize(width: 10, height: 1000, side: 220) == CGSize(width: 44, height: 220))
    }
}
