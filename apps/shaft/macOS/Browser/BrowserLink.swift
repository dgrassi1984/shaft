import AppKit
import Foundation

struct BrowserLink {
    static let hostName = "com.shaft.browser"
    static let extensionIDs = ["jpofceidghbgfjeknkjklabphjpnlnhc"]
    static let allowedOrigins = extensionIDs.map { "chrome-extension://\($0)/" }

    enum Browser: String, CaseIterable {
        case chrome = "Chrome"
        case vivaldi = "Vivaldi"
        case brave = "Brave"
        case edge = "Edge"
        case chromium = "Chromium"
        case arc = "Arc"

        var bundleID: String {
            switch self {
            case .chrome: "com.google.Chrome"
            case .vivaldi: "com.vivaldi.Vivaldi"
            case .brave: "com.brave.Browser"
            case .edge: "com.microsoft.edgemac"
            case .chromium: "org.chromium.Chromium"
            case .arc: "company.thebrowser.Browser"
            }
        }

        var supportFolder: String {
            switch self {
            case .chrome: "Google/Chrome"
            case .vivaldi: "Vivaldi"
            case .brave: "BraveSoftware/Brave-Browser"
            case .edge: "Microsoft Edge"
            case .chromium: "Chromium"
            case .arc: "Arc/User Data"
            }
        }

        var extensionsAddress: String {
            let scheme = self == .chromium ? "chrome" : rawValue.lowercased()
            return "\(scheme)://extensions"
        }
    }

    var applicationSupport = FileManager.default.homeDirectoryForCurrentUser.appending(path: "Library/Application Support")
    var executable = Bundle.main.executableURL

    static func installed(lookup: (String) -> URL? = {
        NSWorkspace.shared.urlForApplication(withBundleIdentifier: $0)
    }) -> [Browser] {
        Browser.allCases.filter { lookup($0.bundleID) != nil }
    }

    static func parentBrowser() -> Browser? {
        guard let bundleID = NSRunningApplication(processIdentifier: getppid())?.bundleIdentifier else { return nil }
        return Browser.allCases.first { $0.bundleID == bundleID }
    }

    func manifestURL(for browser: Browser) -> URL {
        applicationSupport.appending(path: browser.supportFolder)
            .appending(path: "NativeMessagingHosts/\(Self.hostName).json")
    }

    func install(_ browser: Browser) throws {
        guard let executable else { throw CocoaError(.fileNoSuchFile) }
        let url = manifestURL(for: browser)
        let manifest = try JSONSerialization.data(withJSONObject: [
            "name": Self.hostName,
            "description": "SHAFT Browser Tabs",
            "path": executable.path,
            "type": "stdio",
            "allowed_origins": Self.allowedOrigins,
        ], options: [.sortedKeys, .withoutEscapingSlashes])
        if (try? Data(contentsOf: url)) == manifest { return }
        try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        try manifest.write(to: url, options: .atomic)
    }

    func remove(_ browser: Browser) throws {
        do {
            try FileManager.default.removeItem(at: manifestURL(for: browser))
        } catch let error as CocoaError where error.code == .fileNoSuchFile {
            // Already unlinked.
        }
    }

    /// Only an installed app: a build run from elsewhere must not take the link over from it.
    var isInstalledApp: Bool {
        guard let path = executable?.path else { return false }
        let home = FileManager.default.homeDirectoryForCurrentUser.appending(path: "Applications").path
        return path.hasPrefix("/Applications/") || path.hasPrefix(home + "/")
    }

    func repair(_ browser: Browser) throws {
        guard FileManager.default.fileExists(atPath: manifestURL(for: browser).path) else { return }
        try install(browser)
    }
}
