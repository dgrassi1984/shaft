import Foundation

extension APIClient {
    public func linkScreen(host: String, device: String, version: String, permission: Bool) async throws {
        let path = "/app/v1/screen/link"
        let body = ScreenLinkBody(host: host, device: device, version: version, permission: permission)
        let answer: ScreenAcknowledgement = try await post(path, json: body, timeout: 15)
        guard answer.ok else { throw APIError.decoding(path: path, message: "Link was not acknowledged.") }
    }

    public func screenWork(host: String) async throws -> ScreenWork.Request? {
        #if os(macOS)
        try await screenWork(host: host, idleSeconds: ScreenCapturePolicy.localIdleTime())
        #else
        try await screenWork(host: host, idleSeconds: .infinity)
        #endif
    }

    public func screenWork(host: String, idleSeconds: TimeInterval) async throws -> ScreenWork.Request? {
        let path = "/app/v1/screen/work"
        let idle = ScreenCapturePolicy.wholeIdleSeconds(idleSeconds)
        var request = makeRequest("GET", path, query: [
            .init(name: "host", value: host), .init(name: "wait", value: "25"), .init(name: "idle", value: String(idle)),
        ])
        request.timeoutInterval = 35
        let (data, _) = try await send(request, path: path)
        let work: ScreenWork = try Self.decode(data, path: path)
        return work.request
    }

    public func answerScreen(_ answer: ScreenAnswer) async throws {
        let path = "/app/v1/screen/answer"
        var request = makeRequest("POST", path)
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try answer.body()
        request.timeoutInterval = 15
        _ = try await send(request, path: path)
    }

    private struct ScreenLinkBody: Encodable {
        let host: String
        let device: String
        let version: String
        let permission: Bool
    }

    private struct ScreenAcknowledgement: Decodable {
        let ok: Bool
    }
}

public enum ScreenScope: String, Codable, Sendable {
    case window, screen
}

public struct ScreenWork: Decodable, Sendable {
    public let request: Request?

    public struct Request: Decodable, Sendable {
        public let id: String
        public let op: Operation
        public let args: Arguments

        public enum Operation: String, Decodable, Sendable {
            case look
        }

        public struct Arguments: Decodable, Sendable {
            public let scope: ScreenScope
            public let never: [String]
        }
    }
}

public struct ScreenAnswer: Encodable, Sendable {
    public enum Failure: String, Encodable, Sendable {
        case noPermission = "no-permission"
        case locked, never
        case noWindow = "no-window"
        case failed
    }

    public struct Capture: Encodable, Sendable {
        public let jpeg: Data
        public let scope: ScreenScope
        public let app: String
        public let bundle: String
        public let title: String
        public let width: Int
        public let height: Int

        public init(jpeg: Data, scope: ScreenScope, app: String, bundle: String, title: String, width: Int, height: Int) {
            self.jpeg = jpeg
            self.scope = scope
            self.app = app
            self.bundle = bundle
            self.title = title
            self.width = width
            self.height = height
        }
    }

    private let host: String
    private let id: String
    private let ok: Bool
    private let result: Capture?
    private let error: Failure?
    private let message: String?

    public init(host: String, id: String, result: Capture) {
        (self.host, self.id, ok, self.result, error, message) = (host, id, true, result, nil, nil)
    }

    public init(host: String, id: String, error: Failure, message: String) {
        (self.host, self.id, ok, result, self.error, self.message) = (host, id, false, nil, error, message)
    }

    func body() throws -> Data {
        let encoder = SHAFTJSON.encoder()
        let data = try encoder.encode(self)
        guard data.count <= 30_000_000 else {
            return try encoder.encode(ScreenAnswer(host: host, id: id, error: .failed,
                                                   message: "The screen capture is too large."))
        }
        return data
    }
}
