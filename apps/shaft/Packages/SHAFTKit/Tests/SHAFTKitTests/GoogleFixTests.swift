import Foundation
import Testing
@testable import SHAFTKit

/// A Google refusal's steps (§1.5 `fix`): the reported "lacks drive.file" export error came as text only.
struct GoogleFixTests {
    static let fix = #"""
    {"kind":"google_scope","alias":"axyon","address":"op@example.test","client":"axyon",
     "command":"shaft google login axyon op@example.test","web":false,"scope":"drive.file",
     "console":"https://console.cloud.google.com/auth/scopes?project=123456789012"}
    """#

    @Test func refusalAndAccountCarryTheFix() throws {
        let refusal = try JSONDecoder().decode(ServerError.self, from: Data(#"""
            {"code":"refused","message":"Exporting to Google Docs needs Log in again.","fix":\#(Self.fix)}
            """#.utf8))
        let fix = try #require(refusal.fix)
        #expect(fix.missingScope)
        #expect(fix.scope == "drive.file")
        #expect(fix.consoleURL?.absoluteString == "https://console.cloud.google.com/auth/scopes?project=123456789012")
        #expect(fix.loginArguments == ["google", "login", "axyon", "op@example.test"])
        let account = try JSONDecoder().decode(DeckGoogleAccount.self, from: Data(#"""
            {"alias":"axyon","email":"op@example.test","ready":false,"why":"lacks drive.file","fix":\#(Self.fix)}
            """#.utf8))
        #expect(account.fix == fix)
        // An older server sends no fix: still decodes.
        let plain = try JSONDecoder().decode(ServerError.self, from: Data(#"{"code":"refused","message":"no"}"#.utf8))
        #expect(plain.fix == nil)
    }

    @Test func onlyGoogleCloudOpensAndAnUnknownAddressCannotLogIn() {
        var fix = GoogleFix(kind: "google_login", alias: "work", address: "", client: "personal",
                            command: "shaft google login work <address>", console: "https://evil.example/x")
        #expect(fix.consoleURL == nil)
        #expect(fix.loginArguments == nil)
        fix.address = "a@example.test"
        #expect(fix.loginArguments == ["google", "login", "work", "a@example.test", "--client", "personal"])
    }
}
