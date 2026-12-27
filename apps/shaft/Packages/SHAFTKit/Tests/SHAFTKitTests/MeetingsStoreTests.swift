import Foundation
import Synchronization
import Testing
@testable import SHAFTKit

@MainActor
struct MeetingsStoreTests {
    nonisolated private static let id = "m-20261125-1402-00af"
    nonisolated private static let secondID = "m-20261125-1403-00bf"
    nonisolated private static let base = "/app/v1/meetings"
    nonisolated private static let detail = "\(base)/\(id)"
    nonisolated private static let gallery = "/app/v1/speakers"
    nonisolated private static let processing = #"{"diarisation":"community-1","asr":"whisper","versions":{"mlx-whisper":"0.4.3"}}"#
    nonisolated private static let segment = #"{"start":1.25,"end":8.5,"channel":2,"speaker":"S2","lang":"en","text":"Hello","words":[{"w":"Hello","start":1.25,"end":1.75}]}"#
    nonisolated private static let person = #"{"id":"p-12345678","name":"Ada","created":"2026-11-25T14:02:31+01:00","count":2}"#

    nonisolated private static func metadata(
        _ state: String, id: String = MeetingsStoreTests.id, transcript: String? = nil,
        audioDeleted: String? = nil, progress: String? = nil, unnamedSpeakers: Int? = nil
    ) -> String {
        let transcriptField = transcript.map { ", \"transcript\": \($0)" } ?? ""
        let audioDeletedField = audioDeleted.map { ", \"audio_deleted\": \"\($0)\"" } ?? ""
        let progressField = progress.map { ", \"progress\": \($0)" } ?? ""
        let countField = unnamedSpeakers.map { ", \"unnamed_speakers\": \($0)" } ?? ""
        return """
        {
          "id": "\(id)", "title": "Planning", "created": "2026-11-25T14:02:31+01:00",
          "started": "2026-11-25T13:21:18+01:00", "ended": "2026-11-25T13:31:18+01:00",
          "mode": "online", "device": "example", "account": null, "state": "\(state)",
          "error": null, "size": 10, "sha256": null, "ext": "m4a", "channels": null,
          "chunk_size": 8388608, "chunks_received": [],
          "processed_with": \(state == "ready" ? processing : "null")\(transcriptField)\(audioDeletedField)\(progressField)\(countField)
        }
        """
    }

    nonisolated private static func speaker(named: Bool) -> String {
        named ? #"{"channel":2,"seconds":7.25,"clips":[[1.25,8.5]],"person":"p-12345678","name":"Ada"}"#
              : #"{"channel":2,"seconds":7.25,"clips":[[1.25,8.5]]}"#
    }

    @Test func detailKeepsTheSameMeetingOnFailureAndResetsForAnotherMeeting() async throws {
        let server = StubServer { _ in .json(200, Self.metadata("ready", transcript: Self.transcript(named: false))) }
        let store = MeetingsStore(client: server.client)
        await store.load(Self.id)
        #expect(store.detailRead.confirmed)
        let detail = try #require(store.detail)
        let segments = store.segments
        #expect(!segments.isEmpty)

        server.setAnswer { _ in .json(500, #"{"error":{"code":"internal","message":"Detail failed."}}"#) }
        await store.load(Self.id)
        #expect(store.detailRead.failure == "Detail failed.")
        #expect(store.detail == detail && store.segments == segments)

        server.setAnswer { _ in throw URLError(.cancelled) }
        await store.load(Self.secondID)
        #expect(store.requestedID == Self.secondID)
        #expect(store.detailRead.isPending(hasRows: false))
        #expect(store.detail == nil && store.segments.isEmpty)

        server.setAnswer { _ in .json(200, Self.metadata("ready", id: Self.secondID)) }
        await store.load(Self.secondID)
        #expect(store.detailRead.confirmed && store.detail?.id == Self.secondID)
    }

    @Test func galleryAndProposalsKeepIndependentReadFailures() async {
        let server = StubServer { request in
            if request.path == Self.gallery {
                return .json(500, #"{"error":{"code":"internal","message":"Gallery failed."}}"#)
            }
            return .json(200, #"{"proposals":[]}"#)
        }
        let store = MeetingsStore(client: server.client)
        await store.loadPeople()
        await store.loadProposals()
        #expect(store.peopleRead.failure == "Gallery failed.")
        #expect(store.proposalsRead.isEmpty(hasRows: !store.proposals.isEmpty))

        server.setAnswer { request in
            if request.path == Self.gallery { return .json(200, #"{"people":[]}"#) }
            return .json(500, #"{"error":{"code":"internal","message":"Proposals failed."}}"#)
        }
        await store.loadProposals()
        await store.loadPeople()
        #expect(store.proposalsRead.failure == "Proposals failed.")
        #expect(store.peopleRead.isEmpty(hasRows: !store.people.isEmpty))
    }

    @Test func accountInventoryCanRetryAfterFailure() async {
        let server = StubServer { _ in .json(500, #"{"error":{"code":"internal","message":"Accounts failed."}}"#) }
        let store = MeetingsStore(client: server.client)
        #expect(store.accountsRead.isPending(hasRows: false))
        await store.loadAccounts()
        #expect(store.accountsRead.failure == "Accounts failed.")

        server.setAnswer { _ in .json(200, #"{"instances":[],"badge":0}"#) }
        await store.loadAccounts()
        #expect(store.accountsRead.isEmpty(hasRows: !store.aliases.isEmpty))
    }

    /// Review 2026-12-01: the title, saved as its field lost the keyboard, went with the account the screen showed
    /// (`null` when unfiled), undoing a filing made meanwhile and Listen's pending one. A rename sends the title only.
    @Test func renameSendsTheTitleOnly() async throws {
        let server = StubServer { request in
            guard request.method == "POST", request.path == Self.detail,
                  let fields = request.json as? [String: Any] else { return Self.unexpected }
            guard fields.count == 1, fields["title"] as? String == "Weekly sync" else { return Self.unexpected }
            return .json(200, Self.metadata("ready")
                .replacingOccurrences(of: #""title": "Planning""#, with: #""title": "Weekly sync""#))
        }
        let store = MeetingsStore(client: server.client)
        var notifications = 0
        store.didMutate = { notifications += 1 }
        #expect(await store.rename(Self.id, title: "Weekly sync"))
        #expect(store.actionError == nil)
        #expect(notifications == 1)
    }

    /// Review 2026-12-11: a title's answer dropped the list refresh under way after a speaker was named, so the row kept
    /// saying "1 voice to name" with nothing left to poll.
    @Test func renameAsksAgainForTheListRefreshItDrops() async throws {
        let lists = Mutex(0)
        let renamed = Mutex(false)
        let server = StubServer { request in
            switch (request.method, request.path) {
            case ("GET", Self.base):
                let call = lists.withLock { $0 += 1; return $0 }
                var answer = StubServer.Response.json(
                    200, "{\"meetings\":[\(Self.metadata("ready", unnamedSpeakers: call == 1 ? 1 : 0))]}")
                if call == 2 {
                    answer.beforeReply = {
                        while !renamed.withLock({ $0 }) { try? await Task.sleep(for: .milliseconds(5)) }
                    }
                }
                return answer
            case ("POST", Self.detail):
                return .json(200, Self.metadata("ready", unnamedSpeakers: 1))
            default: return Self.unexpected
            }
        }
        let store = MeetingsStore(client: server.client)
        await store.refresh()
        let refreshing = Task { await store.refresh() }
        while lists.withLock({ $0 }) < 2 { try await Task.sleep(for: .milliseconds(5)) }
        #expect(await store.rename(Self.id, title: "Planning"))
        renamed.withLock { $0 = true }
        await refreshing.value
        #expect(store.meetings.first?.unnamedSpeakers == 0)
    }

    @Test func fileMeetingSendsAliasAndTitleOrExplicitNullAccount() async throws {
        let server = StubServer { request in
            guard request.method == "POST", request.path == Self.detail,
                  let fields = request.json as? [String: Any] else { return Self.unexpected }
            let metadata = Self.metadata("ready")
            if fields as? [String: String] == ["account": "work", "title": "Weekly sync"] {
                return .json(200, metadata
                    .replacingOccurrences(of: #""account": null"#, with: #""account": "work""#)
                    .replacingOccurrences(of: #""title": "Planning""#, with: #""title": "Weekly sync""#))
            }
            if fields.count == 1, fields["account"] is NSNull { return .json(200, metadata) }
            return Self.unexpected
        }
        let filed = try await server.client.fileMeeting(Self.id, account: "work", title: "Weekly sync")
        #expect(filed.account == "work")
        #expect(filed.title == "Weekly sync")
        let utc = try #require(TimeZone(secondsFromGMT: 0))
        #expect(filed.chatReference(timeZone: utc) ==
                "Meeting \"Weekly sync\" (\(Self.id)), 25 Nov 2026 12:21 — read it with meeting_read(\"\(Self.id)\")")
        let unfiled = try await server.client.fileMeeting(Self.id, account: nil, title: nil)
        #expect(unfiled.account == nil)
        #expect(unfiled.chatReference(timeZone: utc) == nil)
    }

    @Test func leaveUnnamedUpdatesListAndDetailAndCanBeReversed() async throws {
        let original = Self.metadata("ready", unnamedSpeakers: 1)
        let left = String(original.dropLast()) + #", "names_left": true}"#
        let leaving = Mutex(false)
        let server = StubServer { request in
            switch (request.method, request.path) {
            case ("GET", Self.base):
                return .json(200, "{\"meetings\":[\(original)]}")
            case ("GET", Self.detail):
                return .json(200, leaving.withLock { $0 } ? left : original)
            case ("POST", Self.detail):
                guard let fields = request.json as? [String: Bool], fields.count == 1,
                      let leave = fields["leave_unnamed"] else { return Self.unexpected }
                leaving.withLock { $0 = leave }
                return .json(200, leave ? left : original)
            default: return Self.unexpected
            }
        }
        let store = MeetingsStore(client: server.client)
        await store.refresh()
        await store.load(Self.id)
        var notifications = 0
        store.didMutate = { [weak store] in
            #expect(store?.mutating == false)
            notifications += 1
        }
        await store.leaveUnnamed(Self.id, leave: true)
        #expect(store.meetings.first?.namesLeft == true)
        #expect(store.detail?.namesLeft == true)
        #expect(store.actionError == nil)
        #expect(notifications == 1)
        await store.leaveUnnamed(Self.id, leave: false)
        #expect(store.meetings.first?.namesLeft == nil)
        #expect(store.detail?.namesLeft == nil)
        #expect(store.actionError == nil)
        #expect(notifications == 2)
    }

    @Test func refusedLeaveUnnamedKeepsMeetingAndReportsError() async throws {
        let original = Self.metadata("ready", unnamedSpeakers: 0)
        let server = StubServer { request in
            switch (request.method, request.path) {
            case ("GET", Self.base):
                return .json(200, "{\"meetings\":[\(original)]}")
            case ("POST", Self.detail):
                return .json(409, #"{"error":{"code":"refused","message":"No unnamed voices."}}"#)
            default: return Self.unexpected
            }
        }
        let store = MeetingsStore(client: server.client)
        await store.refresh()
        var notifications = 0
        store.didMutate = { notifications += 1 }
        let before = store.meetings
        await store.leaveUnnamed(Self.id, leave: true)
        #expect(store.meetings == before)
        #expect(store.actionError == "No unnamed voices.")
        #expect(!store.mutating)
        #expect(notifications == 0)
    }

    @Test func dismissingAccountSuggestionClearsItFromListAndDetail() async throws {
        let without = Self.metadata("ready")
        let with = String(without.dropLast()) + """
        , "account_suggestion": {"account":"work","people":[{"name":"Guest","meetings":2}],"share":1.0}}
        """
        let dismissed = Mutex(false)
        let server = StubServer { request in
            switch (request.method, request.path) {
            case ("GET", Self.base):
                return .json(200, "{\"meetings\":[\(with)]}")
            case ("GET", Self.detail):
                return .json(200, dismissed.withLock { $0 } ? without : with)
            case ("POST", Self.detail):
                guard request.json as? [String: Bool] == ["dismiss_account_suggestion": true] else {
                    return Self.unexpected
                }
                dismissed.withLock { $0 = true }
                return .json(200, without)
            default:
                return Self.unexpected
            }
        }
        let store = MeetingsStore(client: server.client)
        await store.refresh()
        await store.load(Self.id)
        let meeting = try #require(store.detail)
        let suggestion = try #require(meeting.accountSuggestion)
        #expect(meeting.account == nil)
        #expect(suggestion.account == "work")
        #expect(suggestion.share == 1.0)
        #expect(suggestion.people.map(\.name) == ["Guest"])
        #expect(suggestion.people.map(\.meetings) == [2])

        await store.dismissAccountSuggestion(Self.id)

        let row = try #require(store.meetings.first)
        let detail = try #require(store.detail)
        #expect(store.actionError == nil)
        #expect(row.accountSuggestion == nil)
        #expect(detail.accountSuggestion == nil)
        #expect(detail.account == nil)
    }

    @Test func meetingAccessDecodesOptionalGrantsAndSendsGrantChanges() async throws {
        let without = """
        {"instance":"example","browser":{"installed":null,"run":true},"web_search":false,"telegram":false,
         "mail":[],"calendar":[],"drive":[],"chat":[],"google_accounts":[{"alias":"work","address":"","scopes":[]}]}
        """
        let with = without.dropLast() + #","meetings":[{"account":"work"}]}"#
        let server = StubServer { request in
            switch (request.method, request.path, request.json as? [String: String]) {
            case ("GET", "/app/v1/instances", _):
                return .json(200, #"{"instances":[],"paused":[{"name":"example","since":null}],"badge":0}"#)
            case ("GET", "/app/v1/access/example", _):
                return .json(200, without)
            case ("POST", "/app/v1/access/example", let fields):
                if fields == ["grant": "meetings", "action": "grant", "alias": "work"] {
                    return .json(200, String(with))
                }
                if fields == ["grant": "meetings", "action": "revoke", "alias": "work"] {
                    return .json(200, without)
                }
                if let body = request.json, body.count == 3, body["grant"] as? String == "meetings",
                   body["unfiled"] as? Bool == true {
                    switch body["action"] as? String {
                    case "grant": return .json(200, String(without.dropLast()) + #","meetings_unfiled":true}"#)
                    case "revoke": return .json(200, String(without.dropLast()) + #","meetings_unfiled":false}"#)
                    default: return Self.unexpected
                    }
                }
                return Self.unexpected
            default:
                return Self.unexpected
            }
        }
        let client = server.client
        let before = try await client.access("example")
        #expect(before.meetings == nil)
        #expect(before.meetingsUnfiled == nil)
        let aliases = try await client.meetingAccountAliases()
        #expect(aliases == ["work"])
        let granted = try await client.grantAccess("example", .meetings(alias: "work"))
        #expect(granted.meetings?.map(\.account) == ["work"])
        let revoked = try await client.grantAccess("example", .meetings(alias: "work", action: "revoke"))
        #expect(revoked.meetings == nil)
        let unfiledGranted = try await client.grantAccess("example", .meetingsUnfiled())
        #expect(unfiledGranted.meetingsUnfiled == true)
        let unfiledRevoked = try await client.grantAccess("example", .meetingsUnfiled(action: "revoke"))
        #expect(unfiledRevoked.meetingsUnfiled == false)
    }

    nonisolated private static func transcript(
        named: Bool = false, page: Int = 1, segments: [String] = [segment], total: Int = 1
    ) -> String {
        """
        {
          "meeting": "\(id)", "segments": [\(segments.joined(separator: ","))],
          "gaps": [{"start":9,"end":10.5,"reason":"audio stalled"}],
          "speakers": {"S2":\(speaker(named: named)), "M1":{"channel":1,"seconds":3}},
          "processed_with": \(processing), "page": \(page), "total_segments": \(total)
        }
        """
    }

    nonisolated private static let unexpected = StubServer.Response.json(
        400, #"{"error":{"code":"bad_request","message":"Unexpected request."}}"#
    )

    @Test func decodesOptionalProgressFromMeetingResponses() async throws {
        let known = #"{"stage":"transcribing","fraction":0.42,"eta_seconds":200,"updated":"1970-01-01T01:03:20.125+01:00"}"#
        let unknown = #"{"stage":"new_stage","fraction":0.1,"eta_seconds":null}"#
        let server = StubServer { request in
            guard request.method == "GET" else { return Self.unexpected }
            switch request.path {
            case Self.base:
                let starting = Self.metadata("processing", id: Self.secondID)
                return .json(200, "{\"meetings\":[\(Self.metadata("processing", progress: known)),\(starting)]}")
            case Self.detail:
                return .json(200, Self.metadata("processing", progress: unknown))
            default:
                return Self.unexpected
            }
        }
        let meetings = try await server.client.meetings()
        #expect(meetings.count == 2)
        let progress = try #require(meetings.first?.progress)
        #expect(progress.stage == "transcribing")
        #expect(progress.fraction == 0.42)
        #expect(progress.etaSeconds == 200)
        #expect(progress.updated == Date(timeIntervalSince1970: 200.125))
        #expect(meetings.last?.progress == nil)

        let detail = try await server.client.meeting(Self.id)
        let unknownProgress = try #require(detail.progress)
        #expect(unknownProgress.stage == "new_stage")
        #expect(unknownProgress.etaSeconds == nil)
        #expect(unknownProgress.updated == nil)
    }

    @Test func pollingIntervalFollowsTheCurrentList() async {
        let states = Mutex([["uploading", "queued"], ["queued", "processing"], ["queued"]])
        let server = StubServer { request in
            guard request.method == "GET", request.path == Self.base else { return Self.unexpected }
            let rows = states.withLock { $0.removeFirst() }.enumerated().map { index, state in
                Self.metadata(state, id: index == 0 ? Self.id : Self.secondID)
            }
            return .json(200, "{\"meetings\":[\(rows.joined(separator: ","))]}")
        }
        let store = MeetingsStore(client: server.client)
        await store.refresh()
        #expect(store.pollInterval == .seconds(10))
        await store.refresh()
        #expect(store.pollInterval == .seconds(3))
        await store.refresh()
        #expect(store.pollInterval == .seconds(10))
    }

    @Test func pollsThroughPendingStatesAndStopsWhenReady() async {
        let states = Mutex(["uploading", "queued", "processing", "ready", "failed"])
        let server = StubServer { request in
            guard request.method == "GET", request.path == Self.base else { return Self.unexpected }
            let state = states.withLock { $0.isEmpty ? "failed" : $0.removeFirst() }
            return .json(200, "{\"meetings\":[\(Self.metadata(state))]}")
        }
        let store = MeetingsStore(client: server.client)

        await store.refresh()
        #expect(store.meetings.map(\.state) == ["uploading"])
        await store.poll(every: .zero)

        #expect(store.meetings.map(\.state) == ["ready"])
        #expect(!store.needsPolling)
        #expect(server.requests.count == 4)
    }

    @Test(arguments: [false, true])
    func namesLabelAndReloadsTranscriptAndGalleryEvenIfTheListFails(listFails: Bool) async throws {
        let named = Mutex(false)
        let server = StubServer { request in
            switch (request.method, request.path) {
            case ("GET", Self.base):
                let didName = named.withLock { $0 }
                if didName, listFails {
                    return .json(500, #"{"error":{"code":"internal","message":"Could not refresh meetings."}}"#)
                }
                let row = Self.metadata("ready", unnamedSpeakers: didName ? 0 : 1)
                return .json(200, "{\"meetings\":[\(row)]}")
            case ("GET", Self.detail):
                return .json(200, Self.metadata("ready", transcript: Self.transcript(named: named.withLock { $0 })))
            case ("POST", "\(Self.detail)/speakers"):
                guard request.json as? [String: String] == ["label": "S2", "name": "Ada"] else { return Self.unexpected }
                named.withLock { $0 = true }
                return .json(200, #"{"label":"S2","channel":2,"seconds":7.25,"clips":[[1.25,8.5]],"person":"p-12345678","name":"Ada"}"#)
            case ("GET", Self.gallery):
                return .json(200, "{\"people\":[\(Self.person)]}")
            default:
                return Self.unexpected
            }
        }
        let store = MeetingsStore(client: server.client)
        await store.refresh()
        #expect(store.meetings.first?.unnamedSpeakers == 1)
        await store.load(Self.id)
        let before = try #require(store.detail?.transcript?.speakers["S2"])
        #expect(before.name == nil)
        #expect(before.seconds == 7.25)

        await store.name(Self.id, label: "S2", name: "Ada")

        #expect(store.detail?.transcript?.speakers["S2"]?.name == "Ada")
        #expect(store.people.map { (p: SpeakerPerson) in p.name } == ["Ada"])
        #expect(store.people.first?.count == 2)
        #expect(store.meetings.first?.unnamedSpeakers == (listFails ? 1 : 0))
        #expect(store.listError == (listFails ? "Could not refresh meetings." : nil))
        #expect(store.actionError == nil)
        let post = try #require(server.requests.first { $0.method == "POST" })
        #expect(post.json as? [String: String] == ["label": "S2", "name": "Ada"])
    }

    @Test func deleteSendsTheFlagOnlyWhenChecked() async throws {
        let server = StubServer { request in
            switch (request.method, request.path) {
            case ("GET", Self.base):
                return .json(200, "{\"meetings\":[\(Self.metadata("failed"))]}")
            case ("DELETE", Self.detail):
                return .json(200, #"{"id":"\#(Self.id)","deleted":true}"#)
            default:
                return Self.unexpected
            }
        }
        let client = server.client
        let store = MeetingsStore(client: client)
        await store.refresh()
        #expect(store.meetings.map { (m: Meeting) in m.id } == [Self.id])

        await store.delete(Self.id, forgetVoices: true)
        #expect(store.meetings.isEmpty)
        let receipt = try await client.deleteMeeting(Self.id)
        #expect(receipt.deleted)

        let deletes = server.requests.filter { $0.method == "DELETE" }
        #expect(deletes.map { $0.query("forget_voices") } == ["1", nil])
    }

    @Test func decodesAudioDeletedWhenPresentAndLeavesItNilWhenAbsent() throws {
        let decoder = SHAFTJSON.decoder()
        let before = try decoder.decode(Meeting.self, from: Data(Self.metadata("ready").utf8))
        let after = try decoder.decode(Meeting.self, from: Data(Self.metadata(
            "ready", audioDeleted: "2026-11-25T14:02:31+01:00").utf8))
        #expect(before.audioDeleted == nil)
        #expect(after.audioDeleted == before.created)
    }

    @Test func bulkDeleteRemovesAllSelectedMeetingsInRequestOrder() async {
        let ids = [Self.id, Self.secondID]
        let rows = ids.map { Self.metadata("ready", id: $0) }.joined(separator: ",")
        let server = StubServer { request in
            if request.method == "GET", request.path == Self.base {
                return .json(200, "{\"meetings\":[\(rows)]}")
            }
            guard request.method == "DELETE", request.query("forget_voices") == "1",
                  let id = ids.first(where: { request.path == "\(Self.base)/\($0)" }) else { return Self.unexpected }
            return .json(200, #"{"id":"\#(id)","deleted":true}"#)
        }
        let store = MeetingsStore(client: server.client)
        await store.refresh()
        #expect(store.meetings.map(\.id) == ids)
        var notifications = 0
        store.didMutate = { [weak store] in
            #expect(store?.mutating == false)
            notifications += 1
        }

        await store.delete(ids, forgetVoices: true)

        #expect(store.meetings.isEmpty)
        #expect(store.actionError == nil)
        #expect(notifications == 1)
        #expect(server.requests.filter { $0.method == "DELETE" }.map(\.path) == ids.map { "\(Self.base)/\($0)" })
    }

    @Test(arguments: [false, true])
    func bulkDeleteNotifiesOnlyIfAnySucceeded(firstSucceeds: Bool) async {
        let ids = [Self.id, Self.secondID]
        let rows = ids.map { Self.metadata("ready", id: $0) }.joined(separator: ",")
        let server = StubServer { request in
            if request.method == "GET", request.path == Self.base {
                return .json(200, "{\"meetings\":[\(rows)]}")
            }
            guard request.method == "DELETE" else { return Self.unexpected }
            if firstSucceeds, request.path == Self.detail {
                return .json(200, #"{"id":"\#(Self.id)","deleted":true}"#)
            }
            return .json(409, #"{"error":{"code":"refused","message":"Cannot delete meeting."}}"#)
        }
        let store = MeetingsStore(client: server.client)
        await store.refresh()
        var notifications = 0
        store.didMutate = { [weak store] in
            #expect(store?.mutating == false)
            notifications += 1
        }

        await store.delete(ids, forgetVoices: false)

        #expect(notifications == (firstSucceeds ? 1 : 0))
        #expect(store.meetings.map(\.id) == (firstSucceeds ? [Self.secondID] : ids))
        #expect(store.actionError != nil)
        #expect(!store.mutating)
    }

    /// Bug (review 2026-11-30): a bulk delete stopped at the first failed request, so a meeting already deleted
    /// elsewhere (404) kept the ones after it from ever being tried, and stayed in the list to fail every retry.
    @Test func bulkDeleteGoesPastAMeetingAlreadyGoneAndTriesEveryOne() async {
        let third = "m-20261125-1500-cccc"
        let ids = [Self.id, Self.secondID, third]
        let rows = ids.map { Self.metadata("ready", id: $0) }.joined(separator: ",")
        let server = StubServer { request in
            if request.method == "GET", request.path == Self.base {
                return .json(200, "{\"meetings\":[\(rows)]}")
            }
            guard request.method == "DELETE", let id = ids.first(where: { request.path == "\(Self.base)/\($0)" }) else {
                return Self.unexpected
            }
            if id == Self.secondID {
                return .json(404, #"{"error":{"code":"not_found","message":"No such meeting."}}"#)
            }
            return .json(200, #"{"id":"\#(id)","deleted":true}"#)
        }
        let store = MeetingsStore(client: server.client)
        await store.refresh()

        await store.delete(ids, forgetVoices: false)

        #expect(store.meetings.isEmpty, "the one already gone left the list too")
        #expect(store.actionError == nil)
        #expect(server.requests.filter { $0.method == "DELETE" }.count == 3, "every meeting was tried")
    }

    @Test func bulkAudioDeleteUpdatesRowsInPlaceAndKeepsTheOpenTranscript() async {
        let ids = [Self.id, Self.secondID]
        let rows = ids.map { Self.metadata("ready", id: $0) }.joined(separator: ",")
        let timestamp = "2026-11-25T14:02:31+01:00"
        let deleted = Mutex(Set<String>())
        let server = StubServer { request in
            switch (request.method, request.path) {
            case ("GET", Self.base):
                return .json(200, "{\"meetings\":[\(rows)]}")
            case ("GET", Self.detail):
                let date = deleted.withLock { $0.contains(Self.id) } ? timestamp : nil
                return .json(200, Self.metadata("ready", transcript: Self.transcript(), audioDeleted: date))
            case ("DELETE", "\(Self.detail)/audio"), ("DELETE", "\(Self.base)/\(Self.secondID)/audio"):
                let id = request.path == "\(Self.detail)/audio" ? Self.id : Self.secondID
                _ = deleted.withLock { $0.insert(id) }
                return .json(200, Self.metadata("ready", id: id, audioDeleted: timestamp))
            default:
                return Self.unexpected
            }
        }
        let store = MeetingsStore(client: server.client)
        await store.refresh()
        await store.load(Self.id)
        let originalSegments = store.segments
        #expect(originalSegments.count == 1)

        await store.deleteAudio(Array(ids.reversed()))

        #expect(store.actionError == nil)
        #expect(store.meetings.map(\.id) == ids)
        #expect(store.meetings.map(\.audioDeleted) == store.meetings.map { Optional($0.created) })
        #expect(store.detail?.audioDeleted == store.meetings.first?.audioDeleted)
        #expect(store.segments == originalSegments)
        #expect(server.requests.filter { $0.method == "DELETE" }.map(\.path) ==
                ids.reversed().map { "\(Self.base)/\($0)/audio" })
    }

    @Test func decodesServerTranscriptAndLoadsTheLastPage() async throws {
        let server = StubServer { request in
            guard request.path == Self.detail, let page = request.query("page") else { return Self.unexpected }
            switch page {
            case "1":
                let first = Array(repeating: Self.segment, count: 200)
                return .json(200, Self.metadata("ready", transcript: Self.transcript(named: true, segments: first, total: 201)))
            case "2":
                let last = #"{"start":11,"end":12,"channel":1,"speaker":"M1","lang":"it","text":"Ciao","words":[]}"#
                return .json(200, Self.metadata("ready", transcript: Self.transcript(named: true, page: 2, segments: [last], total: 201)))
            default:
                return Self.unexpected
            }
        }
        let store = MeetingsStore(client: server.client)
        await store.load(Self.id)

        let transcript = try #require(store.detail?.transcript)
        #expect(transcript.meeting == Self.id)
        #expect(transcript.page == 1)
        #expect(transcript.totalSegments == 201)
        #expect(transcript.processedWith?.versions == ["mlx-whisper": "0.4.3"])
        #expect(transcript.recordingGaps == [MeetingTranscript.Gap(start: 9, end: 10.5, reason: "audio stalled")])
        #expect(transcript.gaps == MeetingJSONValue.array([MeetingJSONValue.object(["start": MeetingJSONValue.integer(9), "end": MeetingJSONValue.number(10.5),
                                                  "reason": MeetingJSONValue.string("audio stalled")])]))
        #expect(transcript.speakers["S2"] == MeetingTranscript.Speaker(channel: 2, seconds: 7.25, person: "p-12345678",
                                                   name: "Ada", clips: [[1.25, 8.5]]))
        #expect(transcript.speakers["M1"] == MeetingTranscript.Speaker(channel: 1, seconds: 3, person: nil, name: nil, clips: nil))
        #expect(store.segments.count == 201)
        #expect(store.segments.first == MeetingTranscript.Segment(start: 1.25, end: 8.5, channel: 2, speaker: "S2", lang: "en",
                                              text: "Hello", words: [MeetingTranscript.Word(w: "Hello", start: 1.25, end: 1.75)]))
        #expect(store.segments.last == MeetingTranscript.Segment(start: 11, end: 12, channel: 1, speaker: "M1", lang: "it",
                                             text: "Ciao", words: []))
        #expect(server.requests.map { $0.query("page") } == ["1", "2"])
    }

    @Test func copyTranscriptReturnsTheMarkdownAndSurfacesFailure() async {
        let markdown = "# Planning\n\n**00:00:00 Ada:** Caffè\n"
        let server = StubServer { request in
            guard request.method == "GET", request.header("Accept") == "text/markdown" else {
                return Self.unexpected
            }
            switch request.path {
            case "\(Self.detail)/transcript.md":
                return .init(status: 200, headers: ["Content-Type": "text/markdown; charset=utf-8"],
                             body: Data(markdown.utf8))
            case "\(Self.base)/\(Self.secondID)/transcript.md":
                return .json(404, #"{"error":{"code":"not_found","message":"No published transcript for this meeting."}}"#)
            default:
                return Self.unexpected
            }
        }
        let store = MeetingsStore(client: server.client)
        #expect(await store.copyTranscript(Self.id) == markdown)
        #expect(store.actionError == nil)
        #expect(await store.copyTranscript(Self.secondID) == nil)
        #expect(store.actionError == "No published transcript for this meeting.")
        #expect(!store.copyingTranscript)
    }

    @Test func transcriptTextReturnsThePlainTextAndSurfacesFailure() async {
        let text = "[00:00:00] Ada: Caffè\n"
        let server = StubServer { request in
            guard request.method == "GET", request.header("Accept") == "text/plain" else {
                return Self.unexpected
            }
            switch request.path {
            case "\(Self.detail)/transcript.txt":
                return .init(status: 200, headers: ["Content-Type": "text/plain; charset=utf-8"],
                             body: Data(text.utf8))
            case "\(Self.base)/\(Self.secondID)/transcript.txt":
                return .json(404, #"{"error":{"code":"not_found","message":"No published transcript for this meeting."}}"#)
            case "\(Self.base)/bad-utf8/transcript.txt":
                return .init(status: 200, headers: ["Content-Type": "text/plain; charset=utf-8"],
                             body: Data([0xFF, 0xFE]))
            default:
                return Self.unexpected
            }
        }
        let store = MeetingsStore(client: server.client)
        #expect(await store.transcriptText(Self.id) == text)
        #expect(store.actionError == nil)
        #expect(await store.transcriptText(Self.secondID) == nil)
        #expect(store.actionError == "No published transcript for this meeting.")
        #expect(!store.downloadingTranscript)
        #expect(await store.transcriptText("bad-utf8") == nil)
        #expect(store.actionError == "Could not read the answer to /app/v1/meetings/bad-utf8/transcript.txt: Expected UTF-8 text.")
        #expect(!store.downloadingTranscript)
    }

    @Test func mergesLabelsAndDownloadsTheClipAsBytes() async throws {
        let audio = Data([0x52, 0x49, 0x46, 0x46])
        let server = StubServer { request in
            switch (request.method, request.path) {
            case ("POST", "\(Self.detail)/speakers"):
                guard request.json as? [String: String] == ["label": "S2", "merge_into": "M1"] else { return Self.unexpected }
                return .json(200, #"{"label":"M1","channel":1,"seconds":10.25,"clips":[[12,15]]}"#)
            case ("GET", "\(Self.detail)/clip"):
                guard request.query("speaker") == "M1", request.query("n") == "0" else { return Self.unexpected }
                return .data(audio)
            default:
                return Self.unexpected
            }
        }
        let client = server.client
        let updated = try await client.mergeMeetingSpeakers(Self.id, label: "S2", into: "M1")
        #expect(updated.label == "M1")
        #expect(updated.speaker.seconds == 10.25)
        let clip = try await client.meetingClip(Self.id, speaker: updated.label)
        #expect(clip == audio)
    }

    /// Instances' speaker proposals were confirmed only from the CLI (review 2026-11-27): the app lists them and sends
    /// the operator's decision.
    @Test func listsAndConfirmsAnInstanceProposal() async throws {
        let decided = Mutex(false)
        let proposal = #"{"id":"0123456789abcdef0123456789abcdef","instance":"wisp","meeting":"\#(Self.id)","speaker":"S2","name":"Ada","why":"The invite lists her.","created":"2026-11-25T14:02:31+01:00","state":"pending","revision":"r"}"#
        let server = StubServer { request in
            switch (request.method, request.path) {
            case ("GET", Self.base):
                let row = Self.metadata("ready", unnamedSpeakers: decided.withLock { $0 } ? 0 : 1)
                return .json(200, "{\"meetings\":[\(row)]}")
            case ("GET", "\(Self.base)/proposals"):
                return .json(200, decided.withLock { $0 } ? #"{"proposals":[]}"# : "{\"proposals\":[\(proposal)]}")
            case ("POST", "\(Self.base)/proposals"):
                guard let body = request.json as? [String: Any], body["id"] as? String == "0123456789abcdef0123456789abcdef",
                      body["approve"] as? Bool == true else { return Self.unexpected }
                decided.withLock { $0 = true }
                return .json(200, proposal.replacingOccurrences(of: "pending", with: "confirmed"))
            case ("GET", Self.detail):
                return .json(200, Self.metadata("ready", transcript: Self.transcript(named: decided.withLock { $0 })))
            case ("GET", Self.gallery):
                return .json(200, "{\"people\":[\(Self.person)]}")
            default:
                return Self.unexpected
            }
        }
        let store = MeetingsStore(client: server.client)
        await store.load(Self.id)
        #expect(store.detail?.transcript?.speakers["S2"]?.name == nil)
        await store.loadProposals()
        let pending = try #require(store.proposals.first)
        #expect((pending.instance, pending.speaker, pending.name) == ("wisp", "S2", "Ada"))
        await store.decide(pending, approve: true)
        #expect(store.actionError == nil)
        #expect(store.proposals.isEmpty)
        #expect(store.detail?.transcript?.speakers["S2"]?.name == "Ada")
        #expect(store.meetings.first?.unnamedSpeakers == 0)
    }

    @Test func renamesAndForgetsAGalleryPerson() async throws {
        let server = StubServer { request in
            let path = "\(Self.gallery)/p-12345678"
            switch (request.method, request.path) {
            case ("POST", "\(path)/rename"):
                guard request.json as? [String: String] == ["name": "Ada Lovelace"] else { return Self.unexpected }
                return .json(200, #"{"id":"p-12345678","name":"Ada Lovelace","created":"2026-11-25T14:02:31+01:00"}"#)
            case ("DELETE", path):
                guard request.query("anonymise") == "1" else { return Self.unexpected }
                return .json(200, #"{"id":"p-12345678","deleted":true}"#)
            default:
                return Self.unexpected
            }
        }
        let client = server.client
        let person = try await client.renameSpeaker("p-12345678", name: "Ada Lovelace")
        #expect(person.name == "Ada Lovelace")
        #expect(person.count == nil)
        let receipt = try await client.forgetSpeaker(person.id, anonymise: true)
        #expect(receipt.id == "p-12345678")
        #expect(receipt.deleted)
    }
}
