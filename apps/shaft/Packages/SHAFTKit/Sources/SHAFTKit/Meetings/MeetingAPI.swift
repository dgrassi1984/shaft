import Foundation

public extension APIClient {
    func createMeeting(_ request: MeetingCreate) async throws -> MeetingCreated {
        try await post("/app/v1/meetings", json: request)
    }

    func putMeetingChunk(_ id: String, index: Int, data: Data, timeout: TimeInterval = 60) async throws -> [Int] {
        let path = Self.chunkPath(id, index)
        var request = meetingChunkRequest(id, index: index, length: data.count)
        request.httpBody = data
        request.timeoutInterval = timeout
        let (body, _) = try await send(request, path: path)
        let result: MeetingChunkReceipt = try Self.decode(body, path: path)
        return result.received
    }

    /// `putMeetingChunk` without its body, for an upload from a file (MeetingTransfer).
    internal func meetingChunkRequest(_ id: String, index: Int, length: Int) -> URLRequest {
        var request = makeRequest("PUT", Self.chunkPath(id, index))
        request.setValue("application/octet-stream", forHTTPHeaderField: "Content-Type")
        request.setValue(String(length), forHTTPHeaderField: "Content-Length")
        return request
    }

    /// Whether a request made earlier is this pairing's.
    internal func sends(_ request: URLRequest) -> Bool {
        request.value(forHTTPHeaderField: "Authorization") == credential.bearer
            && request.url?.host() == credential.baseURL.host()
    }

    private static func chunkPath(_ id: String, _ index: Int) -> String { "/app/v1/meetings/\(id)/chunk/\(index)" }

    func meetingUploadStatus(_ id: String) async throws -> UploadStatus {
        try await get("/app/v1/meetings/\(id)/upload")
    }

    func finishMeeting(_ id: String, _ request: FinishRequest) async throws -> Meeting {
        try await post("/app/v1/meetings/\(id)/finish", json: request)
    }

    func meetings() async throws -> [Meeting] {
        let result: MeetingsResponse = try await get("/app/v1/meetings", caching: true)
        return result.meetings
    }

    func meeting(_ id: String, page: Int = 1) async throws -> Meeting {
        try await get("/app/v1/meetings/\(id)", query: [URLQueryItem(name: "page", value: String(page))])
    }

    /// Pass nil for account to unfile the meeting, or nil for title to keep its current title.
    func fileMeeting(_ id: String, account: String?, title: String?) async throws -> Meeting {
        var fields: [String: String?] = ["account": account]
        if let title { fields["title"] = title }
        return try await post("/app/v1/meetings/\(id)", json: fields)
    }

    /// Rename only: the account is not sent, so a filing made meanwhile (or Listen's own, still pending) stands.
    func renameMeeting(_ id: String, title: String) async throws -> Meeting {
        try await post("/app/v1/meetings/\(id)", json: ["title": title])
    }

    func leaveMeetingUnnamed(_ id: String, leave: Bool) async throws -> Meeting {
        try await post("/app/v1/meetings/\(id)", json: ["leave_unnamed": leave])
    }

    func dismissMeetingAccountSuggestion(_ id: String) async throws -> Meeting {
        try await post("/app/v1/meetings/\(id)", json: ["dismiss_account_suggestion": true])
    }

    /// Words this meeting's transcription should spell as written; they apply when it is (re)processed.
    /// `others`: the people besides the operator, which caps the speakers found (nil: any number).
    func setMeetingHints(_ id: String, vocabulary: String, others: Int?) async throws -> Meeting {
        try await post("/app/v1/meetings/\(id)", json: MeetingHints(vocabulary: vocabulary, others: others))
    }

    func meetingAccountAliases() async throws -> [String] {
        guard case let .value(list, _) = try await instances(),
              let instance = list.instances.first?.name ?? list.paused?.first?.name else { return [] }
        return try await access(instance).googleAccounts.map(\.alias)
    }

    func reprocessMeeting(_ id: String) async throws -> Meeting {
        let path = "/app/v1/meetings/\(id)/reprocess"
        let (body, _) = try await send(makeRequest("POST", path), path: path)
        return try Self.decode(body, path: path)
    }

    func deleteMeeting(_ id: String) async throws -> MeetingDeleted {
        try await deleteMeeting(id, forgetVoices: false)
    }

    func deleteMeeting(_ id: String, forgetVoices: Bool) async throws -> MeetingDeleted {
        let path = "/app/v1/meetings/\(id)"
        let query = forgetVoices ? [URLQueryItem(name: "forget_voices", value: "1")] : []
        let (body, _) = try await send(makeRequest("DELETE", path, query: query), path: path)
        return try Self.decode(body, path: path)
    }

    func deleteMeetingAudio(_ id: String) async throws -> Meeting {
        let path = "/app/v1/meetings/\(id)/audio"
        let (body, _) = try await send(makeRequest("DELETE", path), path: path)
        return try Self.decode(body, path: path)
    }

    func speakers() async throws -> [SpeakerPerson] {
        let result: SpeakersResponse = try await get("/app/v1/speakers")
        return result.people
    }

    func renameSpeaker(_ id: String, name: String) async throws -> SpeakerPerson {
        try await post("/app/v1/speakers/\(id)/rename", json: ["name": name])
    }

    func forgetSpeaker(_ id: String, anonymise: Bool = false) async throws -> SpeakerDeleted {
        let path = "/app/v1/speakers/\(id)"
        let query = anonymise ? [URLQueryItem(name: "anonymise", value: "1")] : []
        let (body, _) = try await send(makeRequest("DELETE", path, query: query), path: path)
        return try Self.decode(body, path: path)
    }

    func nameMeetingSpeaker(_ id: String, label: String, name: String) async throws -> MeetingSpeakerUpdate {
        try await post("/app/v1/meetings/\(id)/speakers", json: ["label": label, "name": name])
    }

    func mergeMeetingSpeakers(_ id: String, label: String, into target: String) async throws -> MeetingSpeakerUpdate {
        try await post("/app/v1/meetings/\(id)/speakers", json: ["label": label, "merge_into": target])
    }

    func meetingProposals() async throws -> [MeetingSpeakerProposal] {
        let result: MeetingProposalsResponse = try await get("/app/v1/meetings/proposals")
        return result.proposals
    }

    @discardableResult
    func decideMeetingProposal(_ id: String, approve: Bool) async throws -> MeetingSpeakerProposal {
        try await post("/app/v1/meetings/proposals", json: ProposalDecision(id: id, approve: approve))
    }

    func meetingMarkdown(_ id: String) async throws -> String {
        let path = "/app/v1/meetings/\(id)/transcript.md"
        var request = makeRequest("GET", path)
        request.setValue("text/markdown", forHTTPHeaderField: "Accept")
        let (data, _) = try await send(request, path: path)
        guard let markdown = String(data: data, encoding: .utf8) else {
            throw APIError.decoding(path: path, message: "Expected UTF-8 Markdown.")
        }
        return markdown
    }

    func meetingText(_ id: String) async throws -> String {
        let path = "/app/v1/meetings/\(id)/transcript.txt"
        var request = makeRequest("GET", path)
        request.setValue("text/plain", forHTTPHeaderField: "Accept")
        let (data, _) = try await send(request, path: path)
        guard let text = String(data: data, encoding: .utf8) else {
            throw APIError.decoding(path: path, message: "Expected UTF-8 text.")
        }
        return text
    }

    func meetingClip(_ id: String, speaker: String, n: Int = 0) async throws -> Data {
        let path = "/app/v1/meetings/\(id)/clip"
        let query = [URLQueryItem(name: "speaker", value: speaker), URLQueryItem(name: "n", value: String(n))]
        var request = makeRequest("GET", path, query: query)
        request.setValue("audio/wav", forHTTPHeaderField: "Accept")
        let (data, _) = try await send(request, path: path)
        return data
    }
}

public struct MeetingDeleted: Decodable, Sendable, Equatable {
    public let id: String
    public let deleted: Bool
}

public struct SpeakerDeleted: Decodable, Sendable, Equatable {
    public let id: String
    public let deleted: Bool
}

private struct SpeakersResponse: Decodable {
    let people: [SpeakerPerson]
}

private struct MeetingHints: Encodable {
    let vocabulary: String
    let others: Int?

    func encode(to encoder: any Encoder) throws {
        var container = encoder.container(keyedBy: CodingKeys.self)
        try container.encode(vocabulary, forKey: .vocabulary)
        try container.encode(others, forKey: .others)          // null clears the count
    }

    private enum CodingKeys: String, CodingKey { case vocabulary, others }
}

private struct MeetingProposalsResponse: Decodable {
    let proposals: [MeetingSpeakerProposal]
}

private struct ProposalDecision: Encodable {
    let id: String
    let approve: Bool
}

private struct MeetingChunkReceipt: Decodable {
    let received: [Int]
}

struct MeetingsResponse: Decodable, Sendable {
    let meetings: [Meeting]
}
