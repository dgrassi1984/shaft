import Foundation
#if canImport(Darwin)
import Darwin
#endif

/// Which SHAFT screen sent an operator message, and what that screen can do in this build (`surface`).
public struct MessageSurface: Codable, Sendable, Equatable {
    public enum Screen: String, Codable, Sendable, Equatable {
        case carplay, watch, iphone, ipad, mac, unknown
    }

    public enum Capability: String, Codable, Sendable, Equatable {
        case cards, documents, directions
    }

    public var on: Screen
    public var can: [Capability]?

    public init(on: Screen, can: [Capability]? = nil) {
        self.on = on
        self.can = can
    }

    private static let appCapabilities: [Capability] = [.cards, .documents, .directions]

    /// The voice screen in the car has a Route button from iOS 26.4 (CarVoiceController), and no cards or documents.
    public static let carplay: MessageSurface = {
        if #available(iOS 26.4, *) { return MessageSurface(on: .carplay, can: [.directions]) }
        return MessageSurface(on: .carplay, can: [])
    }()
    /// The watch reply map has "Open in Maps".
    public static let watch = MessageSurface(on: .watch, can: [.directions])
    /// The screen is not known (for example, a notification action or a Shortcut).
    public static let unknown = MessageSurface(on: .unknown, can: nil)

    /// This device's own app, readable from any thread and from the Share extension.
    public static let device: MessageSurface = {
        #if os(macOS)
        MessageSurface(on: .mac, can: appCapabilities)
        #elseif os(watchOS)
        .watch
        #elseif os(iOS)
        forIOSModel(hardwareModel())
        #else
        .unknown
        #endif
    }()

    /// Decide iPad vs iPhone from the hardware model string (such as `"iPad16,3"` or `"iPhone17,1"`).
    static func forIOSModel(_ model: String) -> MessageSurface {
        MessageSurface(on: model.hasPrefix("iPad") ? .ipad : .iphone, can: appCapabilities)
    }

    #if os(iOS)
    private static func hardwareModel() -> String {
        #if targetEnvironment(simulator)
        if let simulated = ProcessInfo.processInfo.environment["SIMULATOR_MODEL_IDENTIFIER"], !simulated.isEmpty {
            return simulated
        }
        #endif
        var info = utsname()
        guard uname(&info) == 0 else { return "" }
        return withUnsafeBytes(of: info.machine) { raw in
            String(decoding: raw.prefix { $0 != 0 }, as: UTF8.self)
        }
    }
    #endif
}
