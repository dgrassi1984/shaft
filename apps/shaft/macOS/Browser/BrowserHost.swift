import Foundation
import PDFKit
import Security
import SHAFTKit

enum BrowserHost {
    static let incomingLimit = 64 * 1024 * 1024
    static let outgoingLimit = 1024 * 1024

    enum FrameError: Error, Equatable { case invalidLength, incomplete }

    static func isHostLaunch(_ arguments: [String]) -> Bool {
        arguments.dropFirst().contains(where: BrowserLink.allowedOrigins.contains)
    }

    /// The browser owns the pipe. Closing stdin ends the process even if the server is still long-polling.
    static func run(arguments: [String] = CommandLine.arguments) -> Int32? {
        guard isHostLaunch(arguments) else { return nil }
        signal(SIGPIPE, SIG_IGN)
        SecKeychainSetUserInteractionAllowed(false)
        let session = Session(browser: BrowserLink.parentBrowser()?.rawValue)
        let (messages, input) = AsyncStream<Data>.makeStream(bufferingPolicy: .bufferingOldest(16))
        let worker = Task.detached {
            async let relay: Void = session.relay()
            for await message in messages {
                await session.receive(message)
            }
            await relay
        }
        defer {
            worker.cancel()
            input.finish()
        }

        do {
            while let data = try readFrame(from: .standardInput) {
                if case .dropped = input.yield(data) { return 1 }
            }
            return 0
        } catch {
            return 1
        }
    }

    static func readFrame(from input: FileHandle) throws -> Data? {
        guard let header = try readExactly(4, from: input) else { return nil }
        let length = Int(header.withUnsafeBytes { $0.loadUnaligned(as: UInt32.self).littleEndian })
        guard (1...incomingLimit).contains(length) else { throw FrameError.invalidLength }
        guard let data = try readExactly(length, from: input) else { throw FrameError.incomplete }
        return data
    }

    private static func readExactly(_ count: Int, from input: FileHandle) throws -> Data? {
        var result = Data()
        while result.count < count {
            guard let part = try input.read(upToCount: count - result.count), !part.isEmpty else {
                if result.isEmpty { return nil }
                throw FrameError.incomplete
            }
            result.append(part)
        }
        return result
    }

    static func frame(_ data: Data) throws -> Data {
        guard (1...outgoingLimit).contains(data.count) else { throw FrameError.invalidLength }
        var length = UInt32(data.count).littleEndian
        return withUnsafeBytes(of: &length) { Data($0) } + data
    }

    private static func json(_ data: Data) throws -> [String: Any] {
        guard let object = try JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            throw CocoaError(.coderReadCorrupt)
        }
        return object
    }

    private static func encode(_ object: [String: Any]) throws -> Data {
        try JSONSerialization.data(withJSONObject: object, options: .withoutEscapingSlashes)
    }

    private static func send(_ object: [String: Any]) throws {
        let bytes = try frame(encode(object))
        do {
            try FileHandle.standardOutput.write(contentsOf: bytes)
        } catch {
            // The browser stopped reading. There is no protocol channel left to report through.
            exit(1)
        }
    }

    private static func failure(id: String, code: String, message: String) -> [String: Any] {
        ["id": id, "ok": false, "error": code, "message": message]
    }

    static func pdfText(_ source: Data) -> (text: String, truncated: Bool)? {
        guard let document = PDFDocument(data: source), !document.isLocked else { return nil }
        let limit = 400_000
        var remaining = limit
        var result = ""
        for index in 0..<document.pageCount {
            guard let page = document.page(at: index)?.string, !page.isEmpty else { continue }
            let text = result.isEmpty ? page : "\n\n" + page
            let prefix = text.unicodeScalars.prefix(remaining + 1)
            if prefix.count > remaining {
                result.unicodeScalars.append(contentsOf: prefix.dropLast())
                return (result, true)
            }
            result.unicodeScalars.append(contentsOf: prefix)
            remaining -= prefix.count
        }
        return (result, false)
    }

    private struct Hello: Decodable, Equatable {
        let hello: Int
        let browser: String
        let version: String
        let all_sites: Bool
    }

    private actor Session {
        let host = UUID().uuidString.replacingOccurrences(of: "-", with: "").lowercased()
        let browser: String?
        var hello: Hello?
        var waitingFor: String?
        var answer: [String: Any]?

        init(browser: String?) { self.browser = browser }

        func receive(_ data: Data) {
            if let greeting = try? JSONDecoder().decode(Hello.self, from: data), greeting.hello == 1 {
                hello = greeting
            } else if let waitingFor, answer == nil,
                      let message = try? json(data), message["id"] as? String == waitingFor {
                answer = message
            }
        }

        func relay() async {
            // A dev run's browser passes SHAFT_DEV_DIR on (MacDevSession); nil in a Release build.
            let pairing = MacDevSession.directory.map {
                PairingStore(store: FileCredentialStore(url: $0.appending(path: "credential.json")))
            } ?? (try? PairingStore(store: KeychainStore.forMainBundle()))
            var client: APIClient?
            var linkedHello: Hello?
            var lastState: String?
            var pendingAnswer: Data?
            var delay = 1

            while !Task.isCancelled {
                guard let hello else {
                    try? await Task.sleep(for: .milliseconds(100))
                    continue
                }
                do {
                    guard let credential = try pairing?.current() else { throw APIError.notPaired }
                    if client?.credential != credential {
                        client = APIClient(credential: credential)
                        linkedHello = nil
                        pendingAnswer = nil
                    }
                    guard let api = client else { return }
                    if linkedHello != hello {
                        try await api.linkBrowser(host: host, browser: browser ?? hello.browser,
                                                  version: hello.version, allSites: hello.all_sites)
                        linkedHello = hello
                    }
                    if lastState != "linked" {
                        try send(["state": "linked"])
                        lastState = "linked"
                    }
                    if let data = pendingAnswer {
                        do {
                            try await api.answerBrowser(data)
                        } catch let error as APIError where error.status == 409 {
                            // Expired or already answered.
                        }
                        pendingAnswer = nil
                    }
                    let data = try await api.browserWork(host: host)
                    let envelope = try json(data)
                    if let work = envelope["request"] as? [String: Any], let id = work["id"] as? String {
                        pendingAnswer = try await perform(work, id: id)
                    }
                    delay = 1
                } catch {
                    if Task.isCancelled { return }
                    let apiError = error as? APIError
                    let state = apiError?.isUnpaired == true || apiError?.status == 401 || error is KeychainError
                        ? "unpaired" : "offline"
                    if state != lastState {
                        try? send(["state": state])
                        lastState = state
                    }
                    linkedHello = nil
                    try? await Task.sleep(for: .seconds(delay))
                    delay = min(delay * 2, 20)
                }
            }
        }

        private func perform(_ work: [String: Any], id: String) async throws -> Data {
            var response: [String: Any]
            do {
                try send(work)
                waitingFor = id
                defer {
                    waitingFor = nil
                    answer = nil
                }
                let deadline = ContinuousClock.now.advanced(by: .seconds(30))   // as long as the server waits (tabs.call): longer would hold up the next request
                while answer == nil, ContinuousClock.now < deadline {
                    try await Task.sleep(for: .milliseconds(100))
                }
                if let answer {
                    response = answer
                    if response["ok"] as? Bool == true, var result = response["result"] as? [String: Any],
                       result["kind"] as? String == "pdf" {
                        if let encoded = result.removeValue(forKey: "data") as? String,
                           let bytes = Data(base64Encoded: encoded), let extracted = pdfText(bytes) {
                            result["text"] = extracted.text
                            result["selection"] = ""
                            result["truncated"] = extracted.truncated
                            response["result"] = result
                        } else {
                            response = failure(id: id, code: "failed", message: "SHAFT could not read the PDF.")
                        }
                    }
                } else {
                    response = failure(id: id, code: "failed", message: "The browser did not answer in time.")
                }
            } catch FrameError.invalidLength {
                response = failure(id: id, code: "too-large", message: "The browser request is too large.")
            }
            response["host"] = host
            let data = try encode(response)
            if data.count <= 30_000_000 { return data }
            response = failure(id: id, code: "too-large", message: "The browser answer is too large.")
            response["host"] = host
            return try encode(response)
        }
    }
}
