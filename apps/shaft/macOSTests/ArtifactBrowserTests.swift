import Foundation
import SHAFTKit
import Testing

/// Open in Browser and the web view's own downloads: an Excel export link in an artifact did nothing in the apps.
struct ArtifactBrowserTests {
    private func credential(_ base: String) -> ServerCredential {
        ServerCredential(baseURL: URL(string: base)!, device: "d-1", secret: "s", name: "mac-app", login: "me@example")
    }

    @Test func theArtifactOpensInTheWebUIsArtifactsTab() {
        let url = credential("https://mac.tail1.ts.net:8444").artifactBrowserURL(instance: "wisp", slug: "books")
        #expect(url?.absoluteString == "https://mac.tail1.ts.net:8444/i/wisp/artifacts?a=books")
    }

    /// A Mac paired at its own loopback reaches /app/v1 only: the pages are tailnet-only, so there is nothing to open.
    @Test func aLoopbackPairingHasNoPageToOpen() {
        for base in ["http://127.0.0.1:8785", "http://localhost:8785"] {
            #expect(credential(base).artifactBrowserURL(instance: "wisp", slug: "books") == nil)
        }
    }

    @Test func aDownloadIsSavedUnderAPlainFileName() {
        #expect(ArtifactWebView.downloadName("Biblioteca.xlsx") == "Biblioteca.xlsx")
        #expect(ArtifactWebView.downloadName("../../etc/passwd") == "passwd")
        #expect(ArtifactWebView.downloadName(".hidden") == "hidden")
        #expect(ArtifactWebView.downloadName("a:b.csv") == "a-b.csv")
        #expect(ArtifactWebView.downloadName("") == "download")
        #expect(ArtifactWebView.downloadName("..") == "download")
    }
}
