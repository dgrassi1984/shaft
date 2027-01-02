#if os(macOS)
import CryptoKit
import Foundation
import Testing
@testable import SHAFTKit

enum MacCommandTestData {
    static let secret = Data(0..<32)
    static let nonce = String(repeating: "a", count: 64)
    static let mac = "m-12345678"
    static let id = "0123456789abcdef0123456789abcdef"
    static let instance = "example"

    static func record(_ client: APIClient, grants: [String: MacCommandMode] = ["example": .ask]) -> MacCommandRecord {
        MacCommandRecord(device: client.credential.device, origin: LocalFiles.serverOrigin(client.credential.baseURL),
                         id: mac, name: "Example Mac", secret: secret, grants: grants)
    }

    static func envelope(_ payload: String, key: Data = MacCommandTestData.secret) -> MacCommandWork.Envelope {
        let code = HMAC<SHA256>.authenticationCode(for: Data(payload.utf8), using: SymmetricKey(data: key))
        return .init(payload: payload, mac: MacCommandHex.encode(Data(code)))
    }

    static func run(nonce: String = MacCommandTestData.nonce,
                    changes: [String: Any] = [:]) throws -> MacCommandWork.Envelope {
        let fields: [String: Any] = ["v": 1, "nonce": nonce, "mac": mac, "id": id, "op": "run",
                                    "instance": instance, "how": "approved", "command": "printf ok",
                                    "input": "", "timeout": 1]
        let payload = try JSONSerialization.data(withJSONObject: fields.merging(changes) { _, value in value },
                                                  options: [.sortedKeys])
        return envelope(String(decoding: payload, as: UTF8.self))
    }

    static func work(grants: [String: String], envelope: MacCommandWork.Envelope? = nil) throws -> StubServer.Response {
        var fields: [String: Any] = ["id": mac, "grants": grants, "request": NSNull()]
        if let envelope { fields["request"] = ["payload": envelope.payload, "mac": envelope.mac] }
        let data = try JSONSerialization.data(withJSONObject: fields)
        return .json(200, String(decoding: data, as: UTF8.self))
    }
}

struct MacCommandGateTests {
    private typealias Fixture = MacCommandTestData

    @Test func fixedHMACVector() throws {
        let payload = """
        {"v":1,"nonce":"\(Fixture.nonce)","mac":"\(Fixture.mac)","id":"\(Fixture.id)","op":"run",\
        "instance":"example","how":"approved","command":"echo è","input":"","timeout":5}
        """
        // Python hmac.new(bytes(range(32)), payload.encode("utf-8"), "sha256").hexdigest()
        let code = "0a039cfe0756d797cd62d2bd057a75805f45915c048ac7e6ec647a5d6096e373"
        let server = StubServer { _ in .json(200, "{}") }
        let record = Fixture.record(server.client)
        let request = try MacCommandGate.verify(.init(payload: payload, mac: code), nonce: Fixture.nonce,
                                                record: record).get()
        #expect(request.id == Fixture.id)
        #expect(request.command == "echo è")
    }

    @Test func refusesBeforeReadingUnauthenticatedPayload() throws {
        let server = StubServer { _ in .json(200, "{}") }
        let record = Fixture.record(server.client)
        let good = try Fixture.run()
        let invalid = [
            Fixture.envelope(good.payload, key: Data(repeating: 0, count: 32)),
            MacCommandWork.Envelope(payload: good.payload.replacingOccurrences(of: "printf ok", with: "printf no"),
                                    mac: good.mac),
            MacCommandWork.Envelope(payload: "{", mac: good.mac),
        ]
        for envelope in invalid {
            let result = MacCommandGate.verify(envelope, nonce: Fixture.nonce, record: record)
            guard case .failure(let refusal) = result else {
                Issue.record("An unauthenticated request was accepted.")
                continue
            }
            #expect(refusal == .signature)
        }
    }

    @Test func checksBindingsGrantsAndLimits() throws {
        let server = StubServer { _ in .json(200, "{}") }
        let record = Fixture.record(server.client)
        let invalid = MacCommandGate.Refusal.invalid(id: Fixture.id)
        let denied = MacCommandGate.Refusal.notAllowed(id: Fixture.id)
        let cases: [([String: Any], MacCommandGate.Refusal)] = [
            (["nonce": String(repeating: "b", count: 64)], .nonce),
            (["mac": "m-87654321"], invalid),
            (["instance": "other"], denied),
            (["how": "free"], denied),
            (["how": "always"], invalid),
            (["op": "off"], invalid),
            (["more": 1], invalid),
            (["v": 2], invalid),
            (["command": ""], invalid),
            (["command": " \n"], invalid),
            (["command": "x\0y"], invalid),
            (["command": String(repeating: "a", count: 4001)], invalid),
            (["input": String(repeating: "a", count: 100_001)], invalid),
            (["timeout": 0], invalid),
            (["timeout": 91], invalid),
            (["timeout": true], invalid),
            (["timeout": 1.25], invalid),
        ]
        for (changes, expected) in cases {
            let envelope = try Fixture.run(changes: changes)
            let result = MacCommandGate.verify(envelope, nonce: Fixture.nonce, record: record)
            guard case .failure(let refusal) = result else {
                Issue.record("An invalid request was accepted.")
                continue
            }
            #expect(refusal == expected)
        }

        let limit = try Fixture.run(changes: ["command": String(repeating: "a", count: 4000), "timeout": 90,
                                              "input": String(repeating: "a", count: 99_999) + "\0"])
        let run = try MacCommandGate.verify(limit, nonce: Fixture.nonce, record: record).get()
        #expect(run.mode == .ask)
        #expect(run.timeout == 90)
    }
}
#endif
