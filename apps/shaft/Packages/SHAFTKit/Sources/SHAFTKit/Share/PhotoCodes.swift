import CryptoKit
import Foundation
import ImageIO
import Vision

public struct PhotoCode: Codable, Sendable, Equatable {
    public let type: String
    public let value: String
    /// The code is longer: `value` is only its start.
    public var cut: Bool?

    /// What the server takes of one code.
    static let limit = 1000
}

public enum PhotoCodes {
    public static func read(_ data: Data) async -> [PhotoCode] {
        await scanner.read(data)
    }

    static func readFile(_ url: URL) async -> [PhotoCode] {
        await scanner.read(url)
    }

    /// The first reading in a process loads Vision's model, more than a second: longer than a send waits. Called when
    /// a photo is likely to follow.
    public static func warmUp() {
        Task.detached(priority: .userInitiated) { await scanner.warmUp() }
    }

    private static let scanner = Scanner()

    /// One photo at a time: several full-size photos open together can use more memory than iOS allows.
    private actor Scanner {
        /// The last readings, so a photo sent while the composer still scans it is not scanned again.
        private var recent: [(photo: SHA256.Digest, codes: [PhotoCode])] = []

        private var warm = false

        func warmUp() {
            guard !warm, let blank = CGContext(data: nil, width: 64, height: 64, bitsPerComponent: 8, bytesPerRow: 0,
                                               space: CGColorSpaceCreateDeviceGray(), bitmapInfo: 0)?.makeImage() else { return }
            warm = true
            try? VNImageRequestHandler(cgImage: blank, options: [:]).perform([VNDetectBarcodesRequest()])
        }

        func read(_ url: URL) -> [PhotoCode] {
            guard !Task.isCancelled, let data = try? Data(contentsOf: url, options: .mappedIfSafe) else { return [] }
            return read(data)
        }

        func read(_ data: Data) -> [PhotoCode] {
            guard !Task.isCancelled else { return [] }     // its turn came after the send had stopped waiting
            let photo = SHA256.hash(data: data)
            if let known = recent.first(where: { $0.photo == photo }) { return known.codes }
            let codes = autoreleasepool { detect(data) }
            recent = recent.suffix(19) + [(photo, codes)]
            return codes
        }
    }

    /// An app extension has little memory: a larger photo is read at this size there.
    private static let extensionSide = 4096
    private static let inExtension = Bundle.main.bundlePath.hasSuffix(".appex")

    private static func detect(_ data: Data) -> [PhotoCode] {
        guard let source = CGImageSourceCreateWithData(data as CFData, nil) else { return [] }
        let handler: VNImageRequestHandler
        if inExtension {
            let options: [CFString: Any] = [
                kCGImageSourceCreateThumbnailFromImageAlways: true,
                kCGImageSourceCreateThumbnailWithTransform: true,
                kCGImageSourceThumbnailMaxPixelSize: extensionSide,
            ]
            guard let image = CGImageSourceCreateThumbnailAtIndex(source, 0, options as CFDictionary) else { return [] }
            handler = VNImageRequestHandler(cgImage: image, options: [:])
        } else {
            let properties = CGImageSourceCopyPropertiesAtIndex(source, 0, nil) as? [String: Any]
            let orientation = (properties?[kCGImagePropertyOrientation as String] as? UInt32)
                .flatMap(CGImagePropertyOrientation.init(rawValue:)) ?? .up
            handler = VNImageRequestHandler(data: data, orientation: orientation, options: [:])
        }
        let request = VNDetectBarcodesRequest()     // The default scans the full image for every supported symbology.
        do { try handler.perform([request]) } catch { return [] }

        var codes: [PhotoCode] = []
        for result in request.results ?? [] {
            guard let value = result.payloadStringValue, !value.isEmpty else { continue }
            let kind = name(result.symbology)
            let code = PhotoCode(type: kind, value: String(value.unicodeScalars.prefix(PhotoCode.limit)),
                                 cut: value.unicodeScalars.count > PhotoCode.limit ? true : nil)
            if !codes.contains(code) { codes.append(code) }
            if codes.count == 8 { break }
        }
        return codes
    }

    private static func name(_ symbology: VNBarcodeSymbology) -> String {
        switch symbology {
        case .aztec: "Aztec"
        case .codabar: "Codabar"
        case .code39: "Code 39"
        case .code39Checksum: "Code 39 Checksum"
        case .code39FullASCII: "Code 39 Full ASCII"
        case .code39FullASCIIChecksum: "Code 39 Full ASCII Checksum"
        case .code93: "Code 93"
        case .code93i: "Code 93i"
        case .code128: "Code 128"
        case .dataMatrix: "Data Matrix"
        case .ean8: "EAN-8"
        case .ean13: "EAN-13"
        case .gs1DataBar: "GS1 DataBar"
        case .gs1DataBarExpanded: "GS1 DataBar Expanded"
        case .gs1DataBarLimited: "GS1 DataBar Limited"
        case .i2of5: "Interleaved 2 of 5"
        case .i2of5Checksum: "Interleaved 2 of 5 Checksum"
        case .itf14: "ITF-14"
        case .msiPlessey: "MSI Plessey"
        case .microPDF417: "Micro PDF417"
        case .microQR: "Micro QR"
        case .pdf417: "PDF417"
        case .qr: "QR"
        case .upce: "UPC-E"
        default: "Barcode"
        }
    }

    /// Nil when the reading did not finish in time, so a photo sent again is read again. Vision can still be inside a
    /// synchronous request when the deadline passes.
    static func before(_ deadline: ContinuousClock.Instant, read: @escaping @Sendable () async -> [PhotoCode])
        async -> [PhotoCode]? {
        guard ContinuousClock.now < deadline, !Task.isCancelled else { return nil }
        let (results, result) = AsyncStream<[PhotoCode]>.makeStream()
        let work = Task.detached(priority: .userInitiated) {
            let codes = await read()
            if ContinuousClock.now < deadline { result.yield(codes) }
            result.finish()
        }
        let timeout = Task {
            try? await Task.sleep(until: deadline, clock: .continuous)
            result.finish()
        }
        defer {
            work.cancel()
            timeout.cancel()
        }
        var next = results.makeAsyncIterator()
        return await next.next()
    }
}

extension OutgoingMessage {
    /// Resolve any images that were sent before the draft's scan completed. Keep a single deadline for the send.
    public mutating func readPhotoCodes() async {
        let deadline = ContinuousClock.now + .milliseconds(500)
        let unread = files.enumerated().filter { $0.element.needsPhotoCodes }
        await withTaskGroup(of: (Int, [PhotoCode]?).self) { group in
            for (index, file) in unread {
                group.addTask {
                    let codes = await PhotoCodes.before(deadline) { await PhotoCodes.readFile(file.fileURL) }
                    return (index, codes)
                }
            }
            for await (index, codes) in group { files[index].photoCodes = codes }
        }
    }
}

extension OutgoingFile {
    var needsPhotoCodes: Bool { photoCodes == nil && mimeType.hasPrefix("image/") }
}
