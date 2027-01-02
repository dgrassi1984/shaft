import Foundation

public enum MacCommandMode: String, Codable, Sendable, CaseIterable {
    case ask, free
}

public struct RemoteMac: Codable, Sendable, Equatable, Identifiable {
    public let id: String
    public let name: String
    public let live: Bool
    public let this: Bool
    public let grants: [String: String]

    public func mode(of instance: String) -> MacCommandMode? {
        grants[instance].flatMap(MacCommandMode.init(rawValue:))
    }
}

public struct RemoteMacRun: Codable, Sendable, Equatable, Identifiable {
    public let run: String
    public let ts: String
    public let instance: String
    public let what: String
    public let how: String
    public let state: String
    public let exit: Int?
    public let seconds: Double?
    public var id: String { run }
}

extension APIClient {
    public func remoteMacs() async throws -> [RemoteMac] {
        let reply: RemoteMacList = try await get("/app/v1/mac-commands")
        return reply.macs
    }

    public func turnOffRemoteMac(id: String) async throws {
        let path = try remoteMacPath(id)
        let reply: MacCommandAcknowledgement = try await post(path + "/off", json: MacCommandEmptyBody(), timeout: 15)
        guard reply.ok else {
            throw APIError.decoding(path: path + "/off", message: "Turning off was not acknowledged.")
        }
    }

    public func remoteMacLog(id: String) async throws -> [RemoteMacRun] {
        let path = try remoteMacPath(id)
        let reply: RemoteMacLog = try await get(path + "/log")
        return reply.runs
    }

    private func remoteMacPath(_ id: String) throws -> String {
        guard id.hasPrefix("m-"), MacCommandHex.decode(String(id.dropFirst(2)), count: 4) != nil else {
            throw APIError.decoding(path: "/app/v1/mac-commands", message: "The Mac ID is invalid.")
        }
        return "/app/v1/mac-commands/\(id)"
    }
}

private struct RemoteMacList: Decodable { let macs: [RemoteMac] }
private struct RemoteMacLog: Decodable { let runs: [RemoteMacRun] }
private struct MacCommandEmptyBody: Encodable {}
private struct MacCommandAcknowledgement: Decodable { let ok: Bool }

enum MacCommandHex {
    static func decode(_ text: String, count: Int) -> Data? {
        let bytes = Array(text.utf8)
        guard bytes.count == count * 2 else { return nil }
        var result = Data(capacity: count)
        for index in stride(from: 0, to: bytes.count, by: 2) {
            guard let high = digit(bytes[index]), let low = digit(bytes[index + 1]) else { return nil }
            result.append(high * 16 + low)
        }
        return result
    }

    private static func digit(_ byte: UInt8) -> UInt8? {
        switch byte {
        case 48...57: byte - 48
        case 97...102: byte - 87
        default: nil
        }
    }

    static func encode(_ bytes: Data) -> String {
        let digits = Array("0123456789abcdef".utf8)
        return String(decoding: bytes.flatMap { [digits[Int($0 >> 4)], digits[Int($0 & 15)]] }, as: UTF8.self)
    }
}

#if os(macOS)
struct MacCommandRegistration: Encodable, Sendable {
    let name: String
    let machine: String
    let secret: String
    let grants: [String: MacCommandMode]
    /// The permission this changes, empty for a new one, and what this Mac had until now: an instance the server no
    /// longer has stays gone, and one left as it was keeps at most what the server has for it.
    let id: String
    let held: [String: MacCommandMode]
}

private struct MacCommandNarrowing: Encodable { let grants: [String: MacCommandMode] }

struct MacCommandRegistrationReply: Decodable, Sendable {
    let id: String
    let name: String
    let grants: [String: String]
}

struct MacCommandWork: Decodable, Sendable {
    struct Envelope: Codable, Sendable {
        let payload: String
        let mac: String
    }

    let id: String
    let grants: [String: String]
    let request: Envelope?
}

struct MacCommandResult: Encodable, Sendable {
    enum Stop: String, Encodable, Sendable {
        case none = "", timeout, output, operatorStop = "operator"
    }

    let exit: Int?
    let out: Data
    let err: Data
    let seconds: Double
    let stopped: Stop

    private enum CodingKeys: String, CodingKey { case exit, out, err, seconds, stopped }

    func encode(to encoder: any Encoder) throws {
        var fields = encoder.container(keyedBy: CodingKeys.self)
        try fields.encode(exit, forKey: .exit)
        try fields.encode(out.base64EncodedString(), forKey: .out)
        try fields.encode(err.base64EncodedString(), forKey: .err)
        try fields.encode(seconds, forKey: .seconds)
        try fields.encode(stopped, forKey: .stopped)
    }
}

struct MacCommandAnswer: Encodable, Sendable {
    enum Code: String, Encodable, Sendable {
        /// Each says that nothing ran, but `unknown`: the command started, and how it ended cannot be told.
        case off, notAllowed = "not-allowed", invalid, busy, failed, unknown
    }

    let id: String
    let ok: Bool
    let result: MacCommandResult?
    let error: Code?
    let message: String?

    init(id: String, result: MacCommandResult) {
        self.id = id
        ok = true
        self.result = result
        error = nil
        message = nil
    }

    init(id: String, error: Code, message: String) {
        self.id = id
        ok = false
        result = nil
        self.error = error
        self.message = message
    }
}

extension APIClient {
    func registerMacCommands(_ body: MacCommandRegistration) async throws -> MacCommandRegistrationReply {
        try await post("/app/v1/mac-commands/on", json: body, timeout: 15)
    }

    /// Only ever narrows, so one that arrives late cannot widen what this Mac allows.
    func narrowMacCommands(_ grants: [String: MacCommandMode]) async throws -> MacCommandRegistrationReply {
        try await post("/app/v1/mac-commands/grants", json: MacCommandNarrowing(grants: grants), timeout: 15)
    }

    func macCommandWork(nonce: String) async throws -> MacCommandWork {
        let path = "/app/v1/mac-commands/work"
        var request = makeRequest("GET", path, query: [.init(name: "wait", value: "25"),
                                                      .init(name: "nonce", value: nonce)])
        request.timeoutInterval = 35
        let (data, _) = try await send(request, path: path)
        return try Self.decode(data, path: path)
    }

    func answerMacCommand(_ answer: MacCommandAnswer, timeout: TimeInterval) async throws {
        let path = "/app/v1/mac-commands/answer"
        var request = makeRequest("POST", path)
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try JSONEncoder().encode(answer)
        request.timeoutInterval = timeout
        _ = try await send(request, path: path)
    }
}
#endif
