import CoreGraphics
import CoreImage
import CoreImage.CIFilterBuiltins
import Foundation
import Testing
@testable import SHAFTKit

struct PhotoCodesTests {
    private func png(_ image: CIImage) throws -> Data {
        try #require(CIContext().pngRepresentation(of: image, format: .RGBA8,
                                                    colorSpace: CGColorSpaceCreateDeviceRGB()))
    }

    @Test func readsQRAndCode128() async throws {
        let qr = CIFilter.qrCodeGenerator()
        qr.message = Data("example QR".utf8)
        let qrImage = try #require(qr.outputImage).transformed(by: .init(scaleX: 8, y: 8))
        let white = CIImage(color: .white).cropped(to: qrImage.extent.insetBy(dx: -32, dy: -32))
        let qrCodes = await PhotoCodes.read(try png(qrImage.composited(over: white)))
        #expect(qrCodes == [PhotoCode(type: "QR", value: "example QR")])

        let barcode = CIFilter.code128BarcodeGenerator()
        barcode.message = Data("Example-128".utf8)
        barcode.quietSpace = 12
        barcode.barcodeHeight = 48
        let bars = try #require(barcode.outputImage).transformed(by: .init(scaleX: 4, y: 4))
        let barcodes = await PhotoCodes.read(try png(bars))
        #expect(barcodes == [PhotoCode(type: "Code 128", value: "Example-128")])
    }

    @Test func aLongCodeIsCutAndSaysSo() async throws {
        let qr = CIFilter.qrCodeGenerator()
        qr.message = Data(String(repeating: "a", count: 1200).utf8)
        let image = try #require(qr.outputImage).transformed(by: .init(scaleX: 8, y: 8))
        let white = CIImage(color: .white).cropped(to: image.extent.insetBy(dx: -32, dy: -32))
        let codes = await PhotoCodes.read(try png(image.composited(over: white)))
        #expect(codes == [PhotoCode(type: "QR", value: String(repeating: "a", count: 1000), cut: true)])
    }

    @Test func aReadingThatIsLateIsNotNoCodes() async {
        let late = await PhotoCodes.before(.now + .milliseconds(50)) {
            try? await Task.sleep(for: .milliseconds(300))
            return []
        }
        #expect(late == nil)
    }

    @Test func noCodesAndUnreadableData() async throws {
        let blank = CIImage(color: .white).cropped(to: CGRect(x: 0, y: 0, width: 200, height: 200))
        let blankCodes = await PhotoCodes.read(try png(blank))
        #expect(blankCodes.isEmpty)
        #expect(await PhotoCodes.read(Data("unreadable".utf8)).isEmpty)
    }
}
