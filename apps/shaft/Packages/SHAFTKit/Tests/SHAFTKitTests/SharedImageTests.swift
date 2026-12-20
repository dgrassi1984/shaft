import Foundation
import ImageIO
import Testing
import UniformTypeIdentifiers
@testable import SHAFTKit

struct SharedImageTests {
    private func picture(type: UTType, orientation: Int = 1) throws -> Data {
        let context = try #require(CGContext(data: nil, width: 320, height: 240, bitsPerComponent: 8,
                                             bytesPerRow: 0, space: CGColorSpaceCreateDeviceRGB(),
                                             bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue))
        context.setFillColor(red: 1, green: 0, blue: 0, alpha: 1)
        context.fill(CGRect(x: 0, y: 0, width: 320, height: 240))
        let image = try #require(context.makeImage())
        let data = NSMutableData()
        let destination = try #require(CGImageDestinationCreateWithData(data, type.identifier as CFString, 1, nil))
        CGImageDestinationAddImage(destination, image, [kCGImagePropertyOrientation: orientation] as CFDictionary)
        try #require(CGImageDestinationFinalize(destination))
        return data as Data
    }

    @Test func portraitHEICBecomesUprightJPEG() throws {
        let heic = try picture(type: .heic, orientation: 6)
        let original = try #require(CGImageSourceCreateWithData(heic as CFData, nil))
        let properties = try #require(CGImageSourceCopyPropertiesAtIndex(original, 0, nil) as? [CFString: Any])
        #expect(properties[kCGImagePropertyOrientation] as? Int == 6)
        let (jpeg, ext) = SharedImage.convert(heic, type: .heic)
        #expect(ext == "jpg")
        let url = FileManager.default.temporaryDirectory.appending(path: "\(UUID().uuidString).heic")
        try heic.write(to: url)
        defer { try? FileManager.default.removeItem(at: url) }
        for bytes in [jpeg, try #require(SharedImage.jpeg(from: url, type: .heic))] {
            let source = try #require(CGImageSourceCreateWithData(bytes as CFData, nil))
            #expect(CGImageSourceGetType(source) == UTType.jpeg.identifier as CFString)
            let image = try #require(CGImageSourceCreateImageAtIndex(source, 0, nil))
            #expect(image.width == 240)
            #expect(image.height == 320)
        }
    }

    @Test(arguments: [UTType.jpeg, .png]) func webImagesPassThrough(type: UTType) throws {
        let data = try picture(type: type)
        let (bytes, _) = SharedImage.convert(data, type: type)
        #expect(bytes == data)
        #expect(SharedImage.jpeg(from: data, type: .image) == nil)
    }

    @Test func invalidHEICKeepsOriginalBytes() {
        let data = Data("invalid image".utf8)
        let (bytes, ext) = SharedImage.convert(data, type: .heic)
        #expect(bytes == data)
        #expect(ext == "heic")
    }
}
