import Foundation
import SHAFTKit
#if os(macOS)
import AppKit
#else
import UIKit
#endif
import UniformTypeIdentifiers

/// Copy file representations inside their callbacks: the provider removes its temporary URL when they return.
@MainActor
enum ShareItemLoader {
    static func load(_ provider: NSItemProvider, index: Int, directory: URL) async -> SharedItem {
        if provider.registeredContentTypes.contains(where: { $0.conforms(to: .directory) }) {
            return .refused("A folder cannot be shared; compress it first.")
        }
        // A file URL takes precedence over a textual representation offered by Files.
        if provider.hasItemConformingToTypeIdentifier(UTType.fileURL.identifier) {
            return await item(provider, type: .fileURL, index: index, directory: directory)
        }
        if provider.hasItemConformingToTypeIdentifier(UTType.url.identifier) {
            return await item(provider, type: .url, index: index, directory: directory)
        }
        let fileType = fileRepresentationType(provider)
        if let type = fileType {
            let name = provider.suggestedName
            let copied: SharedItem? = await withCheckedContinuation { continuation in
                provider.loadFileRepresentation(forTypeIdentifier: type.identifier) { url, _ in
                    guard let url else { continuation.resume(returning: nil); return }
                    do {
                        continuation.resume(returning: try copy(url, name: name, type: type, directory: directory))
                    } catch {
                        continuation.resume(returning: .unsupported(error.localizedDescription))
                    }
                }
            }
            if let copied { return copied }
            return await item(provider, type: type, index: index, directory: directory)
        }
        if provider.hasItemConformingToTypeIdentifier(UTType.plainText.identifier) {
            return await item(provider, type: .plainText, index: index, directory: directory)
        }
        return .unsupported(provider.suggestedName ?? "item \(index + 1) (unsupported type)")
    }

    private static func item(_ provider: NSItemProvider, type: UTType, index: Int,
                             directory: URL) async -> SharedItem {
        let suggested = provider.suggestedName
        return await withCheckedContinuation { continuation in
            provider.loadItem(forTypeIdentifier: type.identifier, options: nil) { value, error in
                do {
                    let result: SharedItem
                    if let url = itemURL(value, type: type) {
                        result = url.isFileURL
                            ? try copy(url, name: suggested, type: type, directory: directory) : .url(url)
                    } else if type.conforms(to: .image), let bytes = imageJPEG(value) {
                        result = try write(bytes, name: "image-\(index + 1).jpg", type: .jpeg, directory: directory)
                    } else if type.conforms(to: .text), let text = value as? String {
                        result = .text(text)
                    } else if let bytes = value as? Data {
                        if type.conforms(to: .text), let text = String(data: bytes, encoding: .utf8) {
                            result = .text(text)
                        } else {
                            let name = filename(suggested ?? "image-\(index + 1)", type: type)
                            result = try write(bytes, name: name, type: type, directory: directory)
                        }
                    } else {
                        result = .unsupported(error?.localizedDescription ?? suggested ?? "item \(index + 1)")
                    }
                    continuation.resume(returning: result)
                } catch {
                    continuation.resume(returning: .unsupported(error.localizedDescription))
                }
            }
        }
    }

    static func isFile(_ provider: NSItemProvider) async -> Bool {
        if provider.registeredContentTypes.contains(where: { $0.conforms(to: .directory) }) { return true }
        if provider.hasItemConformingToTypeIdentifier(UTType.fileURL.identifier) { return true }
        if provider.hasItemConformingToTypeIdentifier(UTType.url.identifier) {
            // Some providers advertise a generic URL even when it points at a file. Count it before any copies.
            return await withCheckedContinuation { continuation in
                provider.loadItem(forTypeIdentifier: UTType.url.identifier, options: nil) { value, _ in
                    continuation.resume(returning: itemURL(value, type: .url)?.isFileURL == true)
                }
            }
        }
        return fileRepresentationType(provider) != nil
    }

    nonisolated private static func itemURL(_ value: Any?, type: UTType) -> URL? {
        if let url = value as? URL { return url }
        guard type.conforms(to: .url),
              let text = (value as? String) ?? (value as? Data).flatMap({ String(data: $0, encoding: .utf8) }),
              let url = URL(string: text), url.scheme != nil else { return nil }
        return url
    }

    private static func fileRepresentationType(_ provider: NSItemProvider) -> UTType? {
        let types = provider.registeredContentTypes
        return types.first { $0.conforms(to: .image) || $0.conforms(to: .movie) }
            ?? types.first { $0.conforms(to: .data) && !$0.conforms(to: .text) }
    }

    nonisolated private static func imageJPEG(_ value: Any?) -> Data? {
        #if os(macOS)
        guard let image = value as? NSImage, let data = image.tiffRepresentation else { return nil }
        return SharedImage.jpeg(from: data, type: .tiff)
        #else
        return (value as? UIImage)?.jpegData(compressionQuality: 0.85)
        #endif
    }

    nonisolated private static func filename(_ name: String, type: UTType) -> String {
        let name = (name as NSString).lastPathComponent
        return (name as NSString).pathExtension.isEmpty
            ? name + "." + (type.preferredFilenameExtension ?? "bin") : name
    }

    nonisolated private static func destination(_ name: String, directory: URL) throws -> URL {
        let folder = directory.appending(path: UUID().uuidString)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        let safe = (name as NSString).lastPathComponent
        return folder.appending(path: safe.isEmpty || safe == "." || safe == ".." ? "attachment" : safe)
    }

    nonisolated private static func copy(_ url: URL, name: String?, type: UTType,
                                        directory: URL) throws -> SharedItem {
        let scoped = url.startAccessingSecurityScopedResource()
        defer { if scoped { url.stopAccessingSecurityScopedResource() } }
        let values = try url.resourceValues(forKeys: [.isDirectoryKey, .isPackageKey, .fileSizeKey])
        if values.isDirectory == true || values.isPackage == true {
            return .refused("A folder cannot be shared; compress it first.")
        }
        let fileType = type.conforms(to: .url) || type == .data
            ? UTType(filenameExtension: url.pathExtension) ?? .data : type
        let name = filename(name ?? url.lastPathComponent, type: fileType)
        guard let size = values.fileSize else { return .unsupported(name) }
        if let message = SharedItems.fileSizeMessage(name: name, bytes: size) {
            return .refused(message)
        }
        if let jpeg = SharedImage.jpeg(from: url, type: fileType) {
            return try write(jpeg, name: jpegName(name), type: .jpeg, directory: directory)
        }
        let target = try destination(name, directory: directory)
        try FileManager.default.copyItem(at: url, to: target)
        return .file(OutgoingFile(name: target.lastPathComponent, mimeType: MultipartForm.mimeType(for: target.lastPathComponent),
                                  fileURL: target))
    }

    nonisolated private static func jpegName(_ name: String) -> String {
        (name as NSString).deletingPathExtension + ".jpg"
    }

    nonisolated private static func write(_ bytes: Data, name: String, type: UTType, directory: URL) throws -> SharedItem {
        if let message = SharedItems.fileSizeMessage(name: name, bytes: bytes.count) { return .refused(message) }
        let jpeg = SharedImage.jpeg(from: bytes, type: type)
        let data = jpeg ?? bytes
        if let message = SharedItems.fileSizeMessage(name: name, bytes: data.count) { return .refused(message) }
        let target = try destination(jpeg == nil ? name : jpegName(name), directory: directory)
        try data.write(to: target)
        return .file(OutgoingFile(name: target.lastPathComponent, mimeType: MultipartForm.mimeType(for: target.lastPathComponent),
                                  fileURL: target))
    }
}
