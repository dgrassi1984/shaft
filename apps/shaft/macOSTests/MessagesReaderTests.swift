import Foundation
import SQLite3
import Testing

/// The app's messages reader over an archive made here: never the operator's, and never a Keychain prompt.
struct MessagesReaderTests {
    private let home: URL
    private let places: MessagesReader.Places

    init() throws {
        home = FileManager.default.temporaryDirectory.appending(path: "messages-reader-\(UUID().uuidString)")
        places = MessagesReader.Places(home: home)
        try FileManager.default.createDirectory(at: places.whatsAppMedia.appending(path: "Media"), withIntermediateDirectories: true)
        var db: OpaquePointer?
        #expect(sqlite3_open(places.whatsAppStore.path, &db) == SQLITE_OK)
        #expect(sqlite3_exec(db, """
            CREATE TABLE ZWAMESSAGE (Z_PK INTEGER PRIMARY KEY, ZTEXT, ZMESSAGEDATE);
            INSERT INTO ZWAMESSAGE VALUES (1, 'ciao "a" \u{1F600}', 818000000.1234567), (2, NULL, 818000001);
            """, nil, nil, nil) == SQLITE_OK)
        sqlite3_close(db)
    }

    private func ask(_ request: [String: Any]) throws -> (head: [String: Any], body: Data) {
        let parts = MessagesReader.reply(to: try JSONSerialization.data(withJSONObject: request), places: places)
        let head = try #require(try JSONSerialization.jsonObject(with: parts[0]) as? [String: Any])
        #expect(parts[0].last == UInt8(ascii: "\n") && parts[0].dropLast().allSatisfy { $0 != UInt8(ascii: "\n") })
        return (head, parts.count > 1 ? parts[1] : Data())
    }

    private func error(_ request: [String: Any]) throws -> String? { try ask(request).head["error"] as? String }

    @Test func anOrdinaryLaunchIsNotTheReader() {
        #expect(MessagesReader.run(arguments: ["/Applications/SHAFT.app/Contents/MacOS/SHAFT"]) == nil)
    }

    @Test func aQueryAnswersRowsAndKeepsATimesEveryDigit() throws {
        let answer = try ask(["op": "whatsapp-query", "sql": "SELECT Z_PK, ZTEXT, ZMESSAGEDATE FROM ZWAMESSAGE WHERE ZMESSAGEDATE >= ?",
                              "params": [818_000_000.1234567]])
        #expect(answer.head["bytes"] as? Int == answer.body.count)
        let rows = try #require((JSONSerialization.jsonObject(with: answer.body) as? [String: Any])?["rows"] as? [[Any]])
        #expect(rows.count == 2)
        #expect(rows[0][1] as? String == "ciao \"a\" \u{1F600}")
        #expect(rows[0][2] as? Double == 818_000_000.1234567)
        #expect(rows[1][1] is NSNull)
    }

    /// The archive is another app's: no statement may change it, attach a file or leave one beside it.
    @Test(arguments: ["DELETE FROM ZWAMESSAGE", "UPDATE ZWAMESSAGE SET ZTEXT = 'x'", "ATTACH DATABASE '/tmp/x' AS x",
                      "CREATE TABLE x (y)", "PRAGMA journal_mode = DELETE", "VACUUM INTO '/tmp/messages-reader-copy'"])
    func nothingButReading(_ sql: String) throws {
        let before = try Data(contentsOf: places.whatsAppStore)
        #expect(try error(["op": "whatsapp-query", "sql": sql]) == "failed")
        #expect(try Data(contentsOf: places.whatsAppStore) == before)
        let beside = try FileManager.default.contentsOfDirectory(atPath: places.whatsApp.path).sorted()
        #expect(beside == ["ChatStorage.sqlite", "Message"])
        #expect(!FileManager.default.fileExists(atPath: "/tmp/messages-reader-copy"))
    }

    @Test func aFileOnlyFromTheMediaFolder() throws {
        try Data("jpeg".utf8).write(to: places.whatsAppMedia.appending(path: "Media/a.jpg"))
        #expect(try ask(["op": "whatsapp-file", "path": "Media/a.jpg"]).body == Data("jpeg".utf8))
        try FileManager.default.createSymbolicLink(at: places.whatsAppMedia.appending(path: "Media/link"),
                                                   withDestinationURL: places.whatsAppStore)
        for path in ["../ChatStorage.sqlite", "Media/../../ChatStorage.sqlite", "Media/link", "Media", "", "Media/none.jpg"] {
            #expect(try error(["op": "whatsapp-file", "path": path]) == "absent", "\(path)")
        }
    }

    @Test func whatIsThere() throws {
        #expect(MessagesReader.whatsAppState(places) == "ready")
        #expect(MessagesReader.signalState(places) == "absent")
        #expect(MessagesReader.whatsAppState(.init(home: home.appending(path: "elsewhere"))) == "absent")
        #expect(try error(["op": "whatsapp-everything"]) == "bad-request")
        #expect(MessagesReader.denied(NSError(domain: NSPOSIXErrorDomain, code: Int(EPERM))))
        #expect(!MessagesReader.denied(NSError(domain: NSPOSIXErrorDomain, code: Int(ENOENT))))
    }
}
