import Foundation
import ImageIO
import UniformTypeIdentifiers

/// Re-encode non-web pictures with their orientation applied, bounded to 4096 pixels on the longest side.
public enum SharedImage {
    public static func convert(_ data: Data, type: UTType) -> (Data, String) {
        if let jpeg = jpeg(from: data, type: type) { return (jpeg, "jpg") }
        return (data, type.preferredFilenameExtension ?? "bin")
    }

    public static func jpeg(from url: URL, type: UTType) -> Data? {
        guard needsConversion(type), let source = CGImageSourceCreateWithURL(url as CFURL, nil) else { return nil }
        return jpeg(source)
    }

    public static func jpeg(from data: Data, type: UTType) -> Data? {
        guard needsConversion(type), let source = CGImageSourceCreateWithData(data as CFData, nil) else { return nil }
        return jpeg(source)
    }

    /// Keep the camera's JPEG bytes and their orientation metadata.
    public static func cameraJPEG(_ data: Data) -> Data? {
        guard let source = CGImageSourceCreateWithData(data as CFData, nil),
              let identifier = CGImageSourceGetType(source), let type = UTType(identifier as String) else { return nil }
        return type.conforms(to: .jpeg) ? data : renderJPEG(source)
    }

    private static func needsConversion(_ type: UTType) -> Bool {
        type.conforms(to: .image) && ![UTType.jpeg, .png, .gif, .webP].contains { type.conforms(to: $0) }
    }

    private static func jpeg(_ source: CGImageSource) -> Data? {
        // A provider can advertise a generic image type even for a web picture.
        guard let identifier = CGImageSourceGetType(source), let type = UTType(identifier as String),
              needsConversion(type) else { return nil }
        return renderJPEG(source)
    }

    private static func renderJPEG(_ source: CGImageSource) -> Data? {
        let options: [CFString: Any] = [
            kCGImageSourceCreateThumbnailFromImageAlways: true,
            kCGImageSourceCreateThumbnailWithTransform: true,
            kCGImageSourceThumbnailMaxPixelSize: 4096,
        ]
        guard let image = CGImageSourceCreateThumbnailAtIndex(source, 0, options as CFDictionary) else { return nil }
        let out = NSMutableData()
        guard let destination = CGImageDestinationCreateWithData(out, UTType.jpeg.identifier as CFString, 1, nil) else {
            return nil
        }
        CGImageDestinationAddImage(destination, image, [kCGImageDestinationLossyCompressionQuality: 0.85] as CFDictionary)
        return CGImageDestinationFinalize(destination) ? out as Data : nil
    }
}
