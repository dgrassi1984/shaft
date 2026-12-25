import Foundation

extension APIClient {
    /// Whether the server takes shared windows: an older one answers without saying so.
    @discardableResult
    public func linkScreen(host: String, device: String, version: String, permission: Bool,
                           sharing: ScreenSharing? = nil) async throws -> Bool {
        let path = "/app/v1/screen/link"
        let body = ScreenLinkBody(host: host, device: device, version: version, permission: permission,
                                  sharing: sharing)
        let answer: ScreenAcknowledgement = try await post(path, json: body, timeout: 15)
        guard answer.ok else { throw APIError.decoding(path: path, message: "Link was not acknowledged.") }
        return answer.sharing == true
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
        let sharing: ScreenSharing?
    }

    private struct ScreenAcknowledgement: Decodable {
        let ok: Bool
        let sharing: Bool?
    }
}

/// The window of this Mac the operator shares: with which instance, and its app.
public struct ScreenSharing: Encodable, Equatable, Sendable {
    public let instance: String
    public let app: String

    public init(instance: String, app: String) {
        self.instance = instance
        self.app = app
    }
}

public enum ScreenScope: String, Codable, Sendable {
    case window, screen
    /// The window the operator shares (only in an answer).
    case shared
}

public struct ScreenWork: Decodable, Sendable {
    public let request: Request?

    public struct Request: Decodable, Sendable {
        public let id: String
        public let op: Operation
        public let args: Arguments

        public enum Operation: String, Decodable, Sendable {
            case look, point
        }

        public struct Arguments: Decodable, Sendable {
            public let scope: ScreenScope
            public let never: [String]
            /// Who asks, and whether the server sent this for the window shared with it (nil from an older server).
            public let instance: String?
            public let shared: Bool?
            /// A point: the text, others on its row and in its column, and the words beside the outline.
            public let text: String?
            public let row: String?
            public let column: String?
            public let note: String?
        }
    }
}

public struct ScreenAnswer: Encodable, Sendable {
    public enum Failure: String, Encodable, Sendable {
        case noPermission = "no-permission"
        case locked, never
        case noWindow = "no-window"
        case notShared = "not-shared"
        case paused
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
        /// The text read in a shared window, row by row.
        public let lines: [String]?

        public init(jpeg: Data, scope: ScreenScope, app: String, bundle: String, title: String, width: Int, height: Int,
                    lines: [String]? = nil) {
            self.jpeg = jpeg
            self.scope = scope
            self.app = app
            self.bundle = bundle
            self.title = title
            self.width = width
            self.height = height
            self.lines = lines
        }
    }

    public struct Pointer: Encodable, Sendable {
        public let pointed: Bool
        public let bundle: String
        public let matches: [String]

        public init(pointed: Bool, bundle: String, matches: [String] = []) {
            self.pointed = pointed
            self.bundle = bundle
            self.matches = matches
        }
    }

    private enum Payload: Encodable, Sendable {
        case capture(Capture), pointer(Pointer)

        func encode(to encoder: any Encoder) throws {
            switch self {
            case .capture(let capture): try capture.encode(to: encoder)
            case .pointer(let pointer): try pointer.encode(to: encoder)
            }
        }
    }

    private let host: String
    private let id: String
    private let ok: Bool
    private let result: Payload?
    private let error: Failure?
    private let message: String?

    public init(host: String, id: String, result: Capture) {
        (self.host, self.id, ok, self.result, error, message) = (host, id, true, .capture(result), nil, nil)
    }

    public init(host: String, id: String, pointer: Pointer) {
        (self.host, self.id, ok, result, error, message) = (host, id, true, .pointer(pointer), nil, nil)
    }

    public init(host: String, id: String, error: Failure, message: String) {
        (self.host, self.id, ok, result, self.error, self.message) = (host, id, false, nil, error, message)
    }

    /// The same answer refused: the operator started or stopped sharing before it was sent.
    public func withdrawn() -> ScreenAnswer {
        .init(host: host, id: id, error: .notShared, message: "What the operator shares changed. Ask again.")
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
