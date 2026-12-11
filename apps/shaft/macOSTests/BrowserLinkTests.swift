import Foundation
import Testing

struct BrowserLinkTests {
    @Test func everyManifestUsesItsBrowsersPerUserFolderAndTracksTheExecutable() throws {
        let root = FileManager.default.temporaryDirectory.appending(path: UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: root) }
        let original = root.appending(path: "Applications/SHAFT.app/Contents/MacOS/SHAFT")
        let moved = root.appending(path: "Moved/SHAFT.app/Contents/MacOS/SHAFT")
        let folders: [BrowserLink.Browser: String] = [
            .chrome: "Google/Chrome", .vivaldi: "Vivaldi", .brave: "BraveSoftware/Brave-Browser",
            .edge: "Microsoft Edge", .chromium: "Chromium", .arc: "Arc/User Data",
        ]
        let link = BrowserLink(applicationSupport: root, executable: original)
        let relocated = BrowserLink(applicationSupport: root, executable: moved)

        for browser in BrowserLink.Browser.allCases {
            let folder = try #require(folders[browser])
            let manifest = root.appending(path: "\(folder)/NativeMessagingHosts/com.shaft.browser.json")
            #expect(link.manifestURL(for: browser) == manifest)
            try relocated.repair(browser)
            #expect(!FileManager.default.fileExists(atPath: manifest.path))
            try link.install(browser)
            let data = try Data(contentsOf: manifest)
            let value = try #require(JSONSerialization.jsonObject(with: data) as? [String: Any])
            #expect(value["name"] as? String == "com.shaft.browser")
            #expect(value["type"] as? String == "stdio")
            #expect(value["path"] as? String == original.path)
            #expect(value["allowed_origins"] as? [String] == ["chrome-extension://jpofceidghbgfjeknkjklabphjpnlnhc/"])

            try relocated.repair(browser)
            let repaired = try JSONSerialization.jsonObject(with: Data(contentsOf: manifest)) as? [String: Any]
            #expect(repaired?["path"] as? String == moved.path)
            try link.remove(browser)
            try link.remove(browser)
            #expect(!FileManager.default.fileExists(atPath: manifest.path))
        }
    }

    @Test func detectionUsesTheInstalledApplicationBundleIDs() {
        var checked = Set<String>()
        let installed = BrowserLink.installed { bundleID in
            checked.insert(bundleID)
            return ["com.vivaldi.Vivaldi", "company.thebrowser.Browser"].contains(bundleID)
                ? URL(fileURLWithPath: "/example/Application.app") : nil
        }
        #expect(installed == [.vivaldi, .arc])
        #expect(checked == ["com.google.Chrome", "com.vivaldi.Vivaldi", "com.brave.Browser",
                            "com.microsoft.edgemac", "org.chromium.Chromium", "company.thebrowser.Browser"])
    }

    @Test func extensionsPagesUseTheBrowsersAddresses() {
        let addresses = Dictionary(uniqueKeysWithValues: BrowserLink.Browser.allCases.map { ($0, $0.extensionsAddress) })
        #expect(addresses == [
            .chrome: "chrome://extensions",
            .vivaldi: "vivaldi://extensions",
            .brave: "brave://extensions",
            .edge: "edge://extensions",
            .chromium: "chrome://extensions",
            .arc: "arc://extensions",
        ])
    }
}
