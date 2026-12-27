import Foundation
import Observation

@MainActor
@Observable
public final class MeetingsStore {
    public private(set) var meetings: [Meeting] = []
    public private(set) var detail: Meeting?
    public private(set) var segments: [MeetingTranscript.Segment] = []
    public private(set) var people: [SpeakerPerson] = []
    public private(set) var aliases: [String] = []
    /// Pending names instances proposed for speakers, every meeting's.
    public private(set) var proposals: [MeetingSpeakerProposal] = []
    public private(set) var loading = false
    public private(set) var listLoaded = false
    public private(set) var loadingDetail = false
    public private(set) var mutating = false
    public private(set) var copyingTranscript = false
    public private(set) var downloadingTranscript = false
    public private(set) var listRead = ReadState()
    public private(set) var detailRead = ReadState()
    public private(set) var peopleRead = ReadState()
    public private(set) var proposalsRead = ReadState()
    public private(set) var accountsRead = ReadState()
    public var listError: String? { listRead.failure }
    public var detailError: String? { detailRead.failure }
    public var peopleError: String? { ReadState.all([peopleRead, proposalsRead]).failure }
    public private(set) var actionError: String?

    /// The app refreshes its sidebar counts after a successful change.
    @ObservationIgnored public var didMutate: (@MainActor () -> Void)?

    @ObservationIgnored private let client: APIClient
    @ObservationIgnored private var listGeneration = 0
    @ObservationIgnored private var detailGeneration = 0
    @ObservationIgnored private var peopleGeneration = 0
    @ObservationIgnored private var proposalsGeneration = 0
    @ObservationIgnored private var accountsGeneration = 0
    public private(set) var requestedID: String?

    public init(client: APIClient) {
        self.client = client
    }

    public var needsPolling: Bool {
        meetings.contains { ["uploading", "queued", "processing"].contains($0.state) }
    }

    var pollInterval: Duration {
        meetings.contains { $0.state == "processing" } ? .seconds(3) : .seconds(10)
    }

    public func refresh() async {
        listGeneration += 1
        let generation = listGeneration
        loading = true
        defer { if listGeneration == generation { loading = false } }
        await client.restoreCached("/app/v1/meetings", as: MeetingsResponse.self,
                                   if: { listGeneration == generation && !listLoaded }) { value, _ in
            meetings = value.meetings
            listLoaded = true
        }
        guard listGeneration == generation, !Task.isCancelled else { return }
        do {
            let result = try await client.meetings()
            guard listGeneration == generation, !Task.isCancelled else { return }
            meetings = result
            listLoaded = true
            listRead.succeed()
        } catch {
            guard listGeneration == generation, !Task.isCancelled else { return }
            listRead.fail(error)
        }
    }

    /// Owned by the visible window. A refresh or a local mutation can restart polling when work appears.
    public func poll() async {
        await poll(every: nil)
    }

    func poll(every interval: Duration?) async {
        while needsPolling && !Task.isCancelled {
            do {
                try await Task.sleep(for: interval ?? pollInterval)
            } catch is CancellationError {
                return
            } catch {
                listRead.fail(error)
                return
            }
            guard needsPolling else { return }
            await refresh()
        }
    }

    public func load(_ id: String) async {
        if requestedID != id {
            requestedID = id
            detailRead.reset()
        }
        detailGeneration += 1
        let generation = detailGeneration
        if detail?.id != id {
            detail = nil
            segments = []
        }
        loadingDetail = true
        defer { if detailGeneration == generation { loadingDetail = false } }

        do {
            var result = try await client.meeting(id)
            var rows = result.transcript?.segments ?? []
            if let transcript = result.transcript {
                var page = transcript.page
                while rows.count < transcript.totalSegments {
                    try Task.checkCancellation()
                    guard detailGeneration == generation else { return }
                    page += 1
                    let next = try await client.meeting(id, page: page)
                    guard let nextTranscript = next.transcript else {
                        // The server no longer has a transcript to page through.
                        result = next
                        rows = []
                        break
                    }
                    guard nextTranscript.page == page,
                          nextTranscript.totalSegments == transcript.totalSegments,
                          nextTranscript.speakers == transcript.speakers,
                          !nextTranscript.segments.isEmpty else {
                        throw APIError.decoding(path: "/app/v1/meetings/\(id)",
                                                message: "The transcript changed while it was loading. Refresh to try again.")
                    }
                    rows.append(contentsOf: nextTranscript.segments)
                }
            }
            guard detailGeneration == generation, !Task.isCancelled else { return }
            detail = result
            segments = rows
            detailRead.succeed()
        } catch {
            guard detailGeneration == generation, !Task.isCancelled else { return }
            detailRead.fail(error)
        }
    }

    public func loadPeople() async {
        peopleGeneration += 1
        let generation = peopleGeneration
        do {
            let result = try await client.speakers()
            guard peopleGeneration == generation, !Task.isCancelled else { return }
            people = result
            peopleRead.succeed()
        } catch {
            guard peopleGeneration == generation, !Task.isCancelled else { return }
            peopleRead.fail(error)
        }
    }

    public func loadProposals() async {
        proposalsGeneration += 1
        let generation = proposalsGeneration
        do {
            let result = try await client.meetingProposals()
            guard proposalsGeneration == generation, !Task.isCancelled else { return }
            proposals = result
            proposalsRead.succeed()
        } catch {
            guard proposalsGeneration == generation, !Task.isCancelled else { return }
            proposalsRead.fail(error)
        }
    }

    public func loadAccounts() async {
        accountsGeneration += 1
        let generation = accountsGeneration
        do {
            let result = try await client.meetingAccountAliases()
            guard accountsGeneration == generation, !Task.isCancelled else { return }
            aliases = result
            accountsRead.succeed()
        } catch {
            guard accountsGeneration == generation, !Task.isCancelled else { return }
            accountsRead.fail(error)
        }
    }

    /// Confirm (enrols the voice under the proposed name) or reject an instance's proposal.
    public func decide(_ proposal: MeetingSpeakerProposal, approve: Bool) async {
        await mutate {
            defer { proposals.removeAll { $0.id == proposal.id } }
            try await client.decideMeetingProposal(proposal.id, approve: approve)
            if approve {
                await refresh()
                if requestedID == proposal.meeting { await load(proposal.meeting) }
                await loadPeople()
            }
        }
        await loadProposals()
    }

    /// Rename a known person everywhere: every meeting that names them shows the new name.
    public func renamePerson(_ person: String, name: String, meeting id: String) async {
        await mutate {
            _ = try await client.renameSpeaker(person, name: name)
            await refresh()
            if requestedID == id { await load(id) }
            await loadPeople()
        }
    }

    /// Forget a known person's voice: no meeting is matched to them again. `anonymise` also turns their name in past
    /// meetings into "Speaker X".
    public func forgetPerson(_ person: String, anonymise: Bool, meeting id: String) async {
        await mutate {
            _ = try await client.forgetSpeaker(person, anonymise: anonymise)
            await refresh()
            if requestedID == id { await load(id) }
            await loadPeople()
        }
    }

    public func name(_ id: String, label: String, name: String) async {
        await mutate {
            _ = try await client.nameMeetingSpeaker(id, label: label, name: name)
            await refresh()
            if requestedID == id { await load(id) }
            await loadPeople()
        }
    }

    public func merge(_ id: String, label: String, into target: String) async {
        await mutate {
            _ = try await client.mergeMeetingSpeakers(id, label: label, into: target)
            await refresh()
            if requestedID == id { await load(id) }
        }
    }

    public func file(_ id: String, account: String?, title: String?) async {
        await mutate {
            let updated = try await client.fileMeeting(id, account: account, title: title)
            await applyMetadataUpdate(updated, to: id)
        }
    }

    /// Rename a meeting, sending its title only. Not dropped while another change runs (a title is saved when its field
    /// loses the keyboard, often as another action starts): it goes as its own request. True when saved.
    @discardableResult
    public func rename(_ id: String, title: String) async -> Bool {
        do {
            let updated = try await client.renameMeeting(id, title: title)
            if let index = meetings.firstIndex(where: { $0.id == id }) {
                // A title is saved while other actions run: the list refresh it drops may carry a speaker's new name,
                // and nothing polls once every meeting is done, so ask again.
                let dropped = loading
                invalidateListRefresh()
                meetings[index] = updated
                if dropped { await refresh() }
            }
            didMutate?()
            return true
        } catch {
            actionError = APIError.from(error)?.message
            return false
        }
    }

    public func leaveUnnamed(_ id: String, leave: Bool) async {
        await mutate {
            let updated = try await client.leaveMeetingUnnamed(id, leave: leave)
            await applyMetadataUpdate(updated, to: id)
        }
    }

    public func dismissAccountSuggestion(_ id: String) async {
        await mutate {
            let updated = try await client.dismissMeetingAccountSuggestion(id)
            await applyMetadataUpdate(updated, to: id)
        }
    }

    private func applyMetadataUpdate(_ updated: Meeting, to id: String) async {
        if let index = meetings.firstIndex(where: { $0.id == id }) {
            invalidateListRefresh()
            meetings[index] = updated
        }
        if requestedID == id { await load(id) }
    }

    /// Save the meeting's vocabulary and process it again with it.
    public func reprocess(_ id: String, vocabulary: String, others: Int?) async {
        await mutate { _ = try await client.setMeetingHints(id, vocabulary: vocabulary, others: others) }
        guard actionError == nil else { return }
        await reprocess(id)
    }

    public func reprocess(_ id: String) async {
        await mutate {
            let updated = try await client.reprocessMeeting(id)
            if let index = meetings.firstIndex(where: { $0.id == id }) {
                invalidateListRefresh()
                meetings[index] = updated
            }
            if requestedID == id { await load(id) }
        }
    }

    public func delete(_ id: String, forgetVoices: Bool) async {
        await delete([id], forgetVoices: forgetVoices)
    }

    /// Each meeting on its own: one that fails does not stop the others, and one already gone (404: deleted from
    /// another device or window) leaves the list as deleted. What failed is said once, after all were tried.
    public func delete(_ ids: [String], forgetVoices: Bool) async {
        await each(ids) { id in
            do {
                _ = try await client.deleteMeeting(id, forgetVoices: forgetVoices)
            } catch where APIError.from(error)?.status == 404 {
                // gone already: it leaves the list as a deleted one does
            }
            invalidateListRefresh()
            meetings.removeAll { $0.id == id }
            if requestedID == id {
                detailGeneration += 1
                requestedID = nil
                detail = nil
                segments = []
                loadingDetail = false
                detailRead.reset()
            }
        }
    }

    /// The audio of each meeting on its own, as `delete`; one already gone leaves the list.
    public func deleteAudio(_ ids: [String]) async {
        await each(ids) { id in
            do {
                let updated = try await client.deleteMeetingAudio(id)
                await applyMetadataUpdate(updated, to: id)
            } catch where APIError.from(error)?.status == 404 {
                invalidateListRefresh()
                meetings.removeAll { $0.id == id }
            }
        }
    }

    /// Run `action` for every id, through to the last; the failures are said together in `actionError`.
    private func each(_ ids: [String], _ action: (String) async throws -> Void) async {
        guard !mutating else { return }
        mutating = true
        actionError = nil
        var failed: [String] = []
        for id in ids {
            do {
                try await action(id)
            } catch {
                let title = meetings.first(where: { $0.id == id })?.title ?? id
                failed.append("\(title.isEmpty ? id : title): \(APIError.from(error)?.message ?? error.localizedDescription)")
            }
        }
        if !failed.isEmpty { actionError = failed.joined(separator: "\n") }
        mutating = false
        if failed.count < ids.count { didMutate?() }
    }

    public func clip(_ id: String, label: String) async throws -> Data {
        try await client.meetingClip(id, speaker: label)
    }

    public func copyTranscript(_ id: String) async -> String? {
        guard !copyingTranscript else { return nil }
        copyingTranscript = true
        actionError = nil
        defer { copyingTranscript = false }
        do {
            return try await client.meetingMarkdown(id)
        } catch {
            actionError = APIError.from(error)?.message
            return nil
        }
    }

    public func transcriptText(_ id: String) async -> String? {
        guard !downloadingTranscript else { return nil }
        downloadingTranscript = true
        actionError = nil
        defer { downloadingTranscript = false }
        do {
            return try await client.meetingText(id)
        } catch {
            actionError = APIError.from(error)?.message
            return nil
        }
    }

    private func invalidateListRefresh() {
        listGeneration += 1
        listLoaded = true
        loading = false
    }

    private func mutate(_ action: () async throws -> Void) async {
        guard !mutating else { return }
        mutating = true
        actionError = nil
        var changed = false
        do {
            try await action()
            changed = true
        } catch {
            actionError = APIError.from(error)?.message
        }
        mutating = false
        if changed { didMutate?() }
    }
}
