import AVFoundation
import SHAFTKit
import SwiftUI

/// Where the meetings are shown, which sets how the list and a meeting sit together.
enum MeetingsLayout {
    /// A window of their own (the Mac's Open in New Window): the list beside the meeting, in a split view.
    case window
    /// The main window's detail pane (Mac, iPad), the app's sidebar to its left: the list beside the meeting.
    case pane
    /// A phone's navigation stack: the list, and a meeting pushed over it.
    case stack
}

/// The meetings: a list (several can be chosen and deleted together, the audio only or whole), and the meeting chosen.
struct MeetingsBrowser<RefreshID: Equatable, Controls: View>: View {
    let client: APIClient
    let layout: MeetingsLayout
    let refreshID: RefreshID
    let clipPlaybackAllowed: Bool
    /// A meeting to open (a tapped notification about it): selected once the list has it, then `opened(id)` is called
    /// (also when the list answered without it: deleted since). A list that failed to load keeps it pending.
    let requested: String?
    private let opened: ((String) -> Void)?
    /// Set while a recording runs: a Stop button in the meeting's toolbar too, where the list's controls are out of
    /// sight (a phone showing a meeting).
    private let stopRecording: (() -> Void)?
    private let controls: () -> Controls
    @State private var store: MeetingsStore
    /// The meetings chosen in the list: one is shown beside it; several are deleted together.
    @State private var selection: Set<String> = []
    /// The meeting pushed over the list (`.stack`).
    @State private var pushed: String?
    @State private var columns = NavigationSplitViewVisibility.all
    @State private var aliases: [String]?
    @State private var accountError: String?
    /// The meetings waiting for the operator to confirm their deletion.
    @State private var deleting: [String]?
    #if os(iOS)
    @State private var editMode: EditMode = .inactive
    #endif

    init(client: APIClient, layout: MeetingsLayout, refreshID: RefreshID, clipPlaybackAllowed: Bool = true,
         requested: String? = nil, opened: ((String) -> Void)? = nil, stopRecording: (() -> Void)? = nil,
         @ViewBuilder controls: @escaping () -> Controls) {
        self.client = client
        self.layout = layout
        self.refreshID = refreshID
        self.clipPlaybackAllowed = clipPlaybackAllowed
        self.requested = requested
        self.opened = opened
        self.stopRecording = stopRecording
        self.controls = controls
        _store = State(initialValue: MeetingsStore(client: client))
    }

    /// The one meeting chosen, shown beside the list.
    private var shown: String? { selection.count == 1 ? selection.first : nil }

    private var editing: Bool {
        #if os(iOS)
        editMode.isEditing
        #else
        false
        #endif
    }

    var body: some View {
        content
            .background(Color.canvas)
            .tint(Color.brand)
            .sheet(isPresented: Binding(get: { deleting != nil }, set: { if !$0 { deleting = nil } })) {
                if let deleting {
                    MeetingsDeleteSheet(meetings: store.meetings.filter { deleting.contains($0.id) }, store: store) {
                        self.deleting = nil
                        #if os(iOS)
                        editMode = .inactive
                        #endif
                    }
                }
            }
            .task { await loadAccounts() }
            .task(id: refreshID) { await store.refresh() }
            .task(id: store.needsPolling) { await store.poll() }
            .task(id: requested) {
                guard let requested else { return }
                await store.refresh()
                guard !Task.isCancelled, store.listError == nil else { return }
                if store.meetings.contains(where: { $0.id == requested }) {
                    open(requested)
                    await store.loadProposals()          // a proposal's tap: the meeting may already be on screen
                }
                opened?(requested)
            }
            .onChange(of: store.meetings.map(\.id)) { _, ids in
                let kept = selection.filter(ids.contains)
                if kept != selection { selection = kept }
                if let pushed, !ids.contains(pushed) { self.pushed = nil }
            }
    }

    @ViewBuilder
    private var content: some View {
        switch layout {
        case .window:
            NavigationSplitView(columnVisibility: $columns) {
                listColumn
                    .navigationSplitViewColumnWidth(min: 220, ideal: 280)
                    .toolbar { listToolbar }
            } detail: {
                detailColumn
                    .toolbar { stopToolbar }
            }
        case .pane:
            HStack(spacing: 0) {
                listColumn
                    .frame(width: 300)
                Divider()
                detailColumn
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            }
            .navigationTitle("Meetings")
            #if os(iOS)
            .navigationBarTitleDisplayMode(.inline)   // Select's edit mode drew a large title over the list
            #endif
            .toolbar {
                listToolbar
                stopToolbar
            }
        case .stack:
            listColumn
                .navigationTitle("Meetings")
                #if os(iOS)
                .navigationBarTitleDisplayMode(.inline)
                #endif
                .toolbar { listToolbar }
                .navigationDestination(item: $pushed) { id in
                    detail(id)
                        .toolbar { stopToolbar }
                }
        }
    }

    private var listColumn: some View {
        VStack(spacing: 0) {
            controls()
            if let error = store.listError { errorLine(error) }
            if let error = store.actionError { errorLine(error) }
            list
        }
        .background(Color.canvas)
    }

    private var list: some View {
        List(selection: $selection) {
            ForEach(store.meetings) { meeting in
                row(meeting)
            }
        }
        .listStyle(.sidebar)
        .scrollContentBackground(.hidden)
        .contextMenu(forSelectionType: String.self) { ids in
            if ids.count == 1, let id = ids.first, let meeting = store.meetings.first(where: { $0.id == id }) {
                CopyMeetingReference(meeting: meeting)
            }
            if !ids.isEmpty {
                Button(ids.count == 1 ? "Delete…" : "Delete \(ids.count) Meetings…", role: .destructive) {
                    askDelete(ids)
                }
                .disabled(store.mutating)
            }
        }
        #if os(macOS)
        .onDeleteCommand { if !selection.isEmpty, !store.mutating { askDelete(selection) } }
        #else
        .environment(\.editMode, $editMode)
        #endif
        .overlay {
            if store.meetings.isEmpty {
                if store.loading {
                    ProgressView()
                } else if store.listError == nil {
                    ContentUnavailableView("No meetings yet", systemImage: "waveform")
                }
            }
        }
    }

    @ViewBuilder
    private func row(_ meeting: Meeting) -> some View {
        #if os(iOS)
        // A tap opens the meeting; in Select mode the list's own checkmarks choose rows instead.
        meetingRow(meeting)
            .frame(maxWidth: .infinity, alignment: .leading)
            .contentShape(Rectangle())
            .onTapGesture { if !editing { open(meeting.id) } }
            .tag(meeting.id)
            .listRowBackground(!editing && layout == .pane && shown == meeting.id
                               ? RoundedRectangle(cornerRadius: Design.Radius.card).fill(Color.rowSelected) : nil)
            .swipeActions(edge: .trailing, allowsFullSwipe: false) {
                Button("Delete", role: .destructive) { askDelete([meeting.id]) }
            }
        #else
        meetingRow(meeting).tag(meeting.id)
        #endif
    }

    @ToolbarContentBuilder
    private var listToolbar: some ToolbarContent {
        ToolbarItem(placement: .primaryAction) {
            Button {
                Task {
                    await store.refresh()
                    if let shown, store.meetings.contains(where: { $0.id == shown }) {
                        await store.load(shown)
                    }
                    await store.loadProposals()
                    await loadAccounts()
                }
            } label: {
                Label("Refresh Meetings", systemImage: "arrow.clockwise")
            }
            .disabled(store.loading || store.mutating)
        }
        #if os(iOS)
        ToolbarItem(placement: .primaryAction) {
            Button(editing ? "Done" : "Select") {
                withAnimation {
                    editMode = editing ? .inactive : .active
                    selection = []
                }
            }
            .disabled(store.meetings.isEmpty && !editing)
        }
        if editing {
            ToolbarItem(placement: .bottomBar) {
                Button(selection.isEmpty ? "Delete" : "Delete \(selection.count)", role: .destructive) {
                    askDelete(selection)
                }
                .disabled(selection.isEmpty || store.mutating)
            }
        }
        #endif
    }

    @ToolbarContentBuilder
    private var stopToolbar: some ToolbarContent {
        if let stopRecording {
            ToolbarItem(placement: .primaryAction) {
                Button("Stop Recording", systemImage: "stop.fill", action: stopRecording)
                    .tint(Color.danger)
            }
        }
    }

    @ViewBuilder
    private var detailColumn: some View {
        if let shown {
            detail(shown)
        } else if selection.count > 1 {
            ContentUnavailableView {
                Label("\(selection.count) meetings selected", systemImage: "waveform")
            } actions: {
                Button("Delete \(selection.count) Meetings…", role: .destructive) { askDelete(selection) }
                    .disabled(store.mutating)
            }
        } else {
            ContentUnavailableView("Select a meeting", systemImage: "waveform")
        }
    }

    @ViewBuilder
    private func detail(_ id: String) -> some View {
        if let meeting = store.meetings.first(where: { $0.id == id }) {
            MeetingDetail(meeting: meeting, store: store, aliases: aliases, accountError: accountError,
                          clipPlaybackAllowed: clipPlaybackAllowed, delete: { askDelete([id]) })
                .id(meeting.id)
        } else {
            ContentUnavailableView("This meeting is no longer here", systemImage: "waveform")
        }
    }

    /// Show `id`: beside the list, or pushed over it on a phone.
    private func open(_ id: String) {
        if layout == .stack {
            pushed = id
        } else {
            selection = [id]
            columns = .all
        }
    }

    /// Ask before deleting: in the list's order, so the confirmation names them as the list shows them.
    private func askDelete(_ ids: Set<String>) {
        let ordered = store.meetings.map(\.id).filter(ids.contains)
        if !ordered.isEmpty { deleting = ordered }
    }

    private func loadAccounts() async {
        do {
            aliases = try await client.meetingAccountAliases()
            accountError = nil
        } catch {
            accountError = APIError.from(error)?.message
        }
    }

    private func errorLine(_ message: String) -> some View {
        Text(message)
            .font(.callout)
            .foregroundStyle(Color.danger)
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(Design.Space.s12)
    }

    private func meetingRow(_ meeting: Meeting) -> some View {
        let color: Color = switch meeting.state {
        case "failed": .danger
        case "ready": .brand
        default: .textSecondary
        }
        return VStack(alignment: .leading, spacing: Design.Space.s4) {
            Text(meeting.displayTitle).font(.headline)
            Text(meeting.started.formatted(date: .abbreviated, time: .shortened))
                .font(.caption)
                .foregroundStyle(Color.textSecondary)
            HStack(spacing: Design.Space.s8) {
                Text(meeting.state.capitalized)
                    .font(Design.Text.pill)
                    .padding(.horizontal, Design.Space.s8)
                    .padding(.vertical, Design.Space.s4)
                    .foregroundStyle(color)
                    .background(color.opacity(0.12), in: .capsule)
                if let ended = meeting.ended {
                    Text(meetingClock(ended.timeIntervalSince(meeting.started)))
                        .font(Design.Text.table)
                        .foregroundStyle(Color.textSecondary)
                }
            }
            if let error = meeting.error {
                Text(error).font(.caption).foregroundStyle(Color.danger)
            }
        }
        .padding(.vertical, Design.Space.s4)
    }
}

private struct MeetingDetail: View {
    let meeting: Meeting
    let store: MeetingsStore
    let aliases: [String]?
    let accountError: String?
    let clipPlaybackAllowed: Bool
    /// Ask to delete this meeting (MeetingsDeleteSheet: its audio only, or all of it).
    let delete: () -> Void
    @State private var draftTitle: String?
    @State private var draftAccount: String?
    @State private var editingVocabulary = false
    @State private var vocabulary = ""
    @State private var others = ""
    @State private var clipLabel: String?
    @State private var player: AVAudioPlayer?
    @State private var playbackError: String?

    private var transcript: MeetingTranscript? {
        guard store.detail?.id == meeting.id else { return nil }
        return store.detail?.transcript
    }

    var body: some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: Design.Space.s20) {
                header
                #if os(iOS)
                if let error = store.actionError { Text(error).foregroundStyle(Color.danger) }
                #endif
                if let error = store.detailError {
                    Text(error).foregroundStyle(Color.danger)
                }
                if let transcript {
                    if meeting.state == "ready" {
                        speakers(transcript)
                        Divider()
                    }
                    transcriptRows(transcript)
                } else if store.loadingDetail {
                    ProgressView()
                }
            }
            .frame(maxWidth: Design.measure, alignment: .leading)
            .padding(Design.Space.gutter)
            .frame(maxWidth: .infinity)
        }
        .background(Color.canvas)
        .task(id: meeting.state) { await store.load(meeting.id) }
        .task(id: clipLabel) {
            if let clipLabel { await play(clipLabel) }
        }
        .onDisappear { stopClip() }
        .onChange(of: clipPlaybackAllowed) { if !clipPlaybackAllowed { stopClip() } }
        .onChange(of: meeting.state) { stopClip() }
        .onChange(of: meeting.title) { if draftTitle == meeting.title { draftTitle = nil } }
        .onChange(of: meeting.account) { if draftAccount == (meeting.account ?? "") { draftAccount = nil } }
        .alert("Words and people", isPresented: $editingVocabulary) {
            TextField("Foresight, BPER, Patricia", text: $vocabulary)
            TextField("People besides you (empty: any)", text: $others)
            Button("Cancel", role: .cancel) {}
            Button("Reprocess") {
                let count = Int(others.trimmingCharacters(in: .whitespaces))
                Task { await store.reprocess(meeting.id, vocabulary: vocabulary, others: count) }
            }
        } message: {
            Text("Names and terms this meeting uses, comma-separated: the transcription spells them as written. How "
                 + "many people spoke besides you: no more voices than that are told apart. The meeting is processed "
                 + "again with them.")
        }
    }

    private var header: some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            Text(meeting.displayTitle).font(.title.bold())
            Text(meeting.started.formatted(date: .long, time: .shortened))
                .foregroundStyle(Color.textSecondary)
            // A transcript of an incomplete recording says so here, not only in the push (Codex review 2026-11-27).
            if let warnings = meeting.warnings, !warnings.isEmpty {
                Label("The recording is incomplete: " + warnings.joined(separator: "; "), systemImage: "exclamationmark.triangle")
                    .font(.callout)
                    .foregroundStyle(Color.warning)
            }
            if let deleted = meeting.audioDeleted {
                Label("Audio deleted \(deleted.formatted(date: .abbreviated, time: .shortened)): the transcript stays, "
                      + "it cannot be processed again.", systemImage: "waveform.slash")
                    .font(.callout)
                    .foregroundStyle(Color.textSecondary)
            }
            // A failed meeting says why at the top of its page, not only in the list (review 2026-11-27).
            if meeting.state == "failed", let error = meeting.error, transcript == nil {
                Text(error).font(.callout).foregroundStyle(Color.danger).textSelection(.enabled)
            }
            filingFields
            if let transcript {
                if meeting.state != "ready" {
                    Text(meeting.state.capitalized).foregroundStyle(Color.textSecondary)
                    if let error = meeting.error {
                        Text(error).foregroundStyle(Color.danger)
                    }
                }
                let names = Set(transcript.speakers.values.compactMap(\.name)).sorted()
                Label(names.isEmpty ? "No named speakers" : names.formatted(.list(type: .and)),
                      systemImage: "person.2")
                    .foregroundStyle(Color.textSecondary)
            }
            ViewThatFits(in: .horizontal) {
                HStack { meetingActions }
                VStack(alignment: .leading) { meetingActions }
            }
        }
    }

    @ViewBuilder
    private var meetingActions: some View {
        CopyMeetingReference(meeting: meeting)
        Button("Reprocess") { Task { await store.reprocess(meeting.id) } }
            .disabled(store.mutating || !canReprocess)
        Button("Words and People…") {
            vocabulary = meeting.vocabulary ?? ""
            others = meeting.others.map(String.init) ?? ""
            editingVocabulary = true
        }
        .disabled(store.mutating || !canReprocess)
        Button("Delete…", role: .destructive, action: delete)
            .disabled(store.mutating)
    }

    /// Processing again needs the audio.
    private var canReprocess: Bool {
        ["ready", "failed"].contains(meeting.state) && meeting.audioDeleted == nil
    }

    private var filingFields: some View {
        let title = draftTitle ?? meeting.title
        let savedAccount = meeting.account ?? ""
        let account = draftAccount ?? savedAccount
        return VStack(alignment: .leading, spacing: Design.Space.s8) {
            LabeledContent("Title") {
                TextField("Title", text: Binding(get: { title }, set: { draftTitle = $0 }))
                    .labelsHidden()
            }
            Picker("Account", selection: Binding(get: { account }, set: { draftAccount = $0 })) {
                Text("Unfiled").tag("")
                if let current = meeting.account, aliases?.contains(current) != true {
                    Text(current).tag(current)
                }
                ForEach(aliases ?? [], id: \.self) { alias in Text(alias).tag(alias) }
            }
            .disabled(aliases == nil)
            if let accountError {
                Text(accountError).font(.callout).foregroundStyle(Color.danger)
            }
            if meeting.account == nil {
                Text("Instances with an unfiled grant can read this transcript when it is ready.")
                    .font(.callout)
                    .foregroundStyle(Color.textSecondary)
                if let suggestion = meeting.accountSuggestion {
                    accountSuggestionCard(suggestion)
                }
            }
            Button("Save") {
                Task {
                    await store.file(meeting.id, account: account.isEmpty ? nil : account,
                                     title: title == meeting.title ? nil : title)
                }
            }
            .disabled(title == meeting.title && account == savedAccount)
        }
        .disabled(store.mutating)
    }

    private func accountSuggestionCard(_ suggestion: Meeting.AccountSuggestion) -> some View {
        let evidence = suggestion.people.prefix(3).map { person in
            "\(person.name): \(person.meetings) \(person.meetings == 1 ? "meeting" : "meetings") in \(suggestion.account)"
        }.joined(separator: ", ")
        return VStack(alignment: .leading, spacing: Design.Space.s4) {
            Text("File under \(suggestion.account)?").fontWeight(.medium)
            Text(evidence).font(.callout).foregroundStyle(Color.textSecondary)
            HStack {
                Button("File") {
                    Task {
                        await store.file(meeting.id, account: suggestion.account, title: nil)
                        if store.meetings.first(where: { $0.id == meeting.id })?.account == suggestion.account {
                            draftAccount = nil
                        }
                    }
                }
                Button("Dismiss") {
                    Task { await store.dismissAccountSuggestion(meeting.id) }
                }
            }
        }
        .padding(Design.Space.s8)
        .background(Color.brand.opacity(0.08), in: RoundedRectangle(cornerRadius: Design.Radius.chip, style: .continuous))
    }

    private func speakers(_ transcript: MeetingTranscript) -> some View {
        let labels = transcript.speakers.keys.sorted()
        return VStack(alignment: .leading, spacing: Design.Space.s12) {
            Text("Speakers").font(.title3.bold())
            if let error = store.peopleError {
                HStack {
                    Text(error).foregroundStyle(Color.danger)
                    Button("Retry") {
                        Task {
                            await store.loadPeople()
                            await store.loadProposals()
                        }
                    }
                }
            }
            if let playbackError { Text(playbackError).foregroundStyle(Color.danger) }
            // More far-end voices than the invitation has other people: likely one voice split in two. Said, not
            // merged: two people can share one invitation (review 2026-11-27).
            let far = labels.filter { $0.hasPrefix("S") && transcript.speakers[$0]?.name == nil }.count
            let invited = max(0, transcript.attendees.count - 1)
            if invited > 0, far > invited, meeting.others == nil {
                Text("The invitation lists \(invited) other \(invited == 1 ? "person" : "people") and the call has \(far) "
                     + "unnamed voices: one may be split in two. Use Merge into…, or Words and People… to give the count.")
                    .font(.callout)
                    .foregroundStyle(Color.textSecondary)
            }
            ForEach(labels, id: \.self) { label in
                if let speaker = transcript.speakers[label] {
                    MeetingSpeakerRow(label: label, speaker: speaker, transcript: transcript,
                                      otherLabels: labels.filter { $0 != label }, people: store.people,
                                      proposals: store.proposals.filter { $0.meeting == meeting.id && $0.speaker == label },
                                      playbackAllowed: clipPlaybackAllowed && meeting.audioDeleted == nil, play: { clipLabel = label },
                                      save: { name in Task { await store.name(meeting.id, label: label, name: name) } },
                                      merge: { target in Task { await store.merge(meeting.id, label: label, into: target) } },
                                      decide: { proposal, approve in Task { await store.decide(proposal, approve: approve) } },
                                      rename: { person, name in
                                          Task { await store.renamePerson(person, name: name, meeting: meeting.id) }
                                      },
                                      forget: { person, anonymise in
                                          Task { await store.forgetPerson(person, anonymise: anonymise, meeting: meeting.id) }
                                      })
                    .disabled(store.mutating || store.loadingDetail || clipLabel != nil)
                }
            }
        }
        .task {
            await store.loadPeople()
            await store.loadProposals()
        }
    }

    private func transcriptRows(_ transcript: MeetingTranscript) -> some View {
        let segments = store.segments.map { segment in
            (start: segment.start, text: "\(meetingClock(segment.start)) \(transcript.displaySpeaker(segment.speaker)): \(segment.text)",
             isGap: false)
        }
        let gaps = transcript.recordingGaps.map { gap in
            (start: gap.start, text: "[gap \(meetingClock(gap.start))–\(meetingClock(gap.end)): \(gap.reason)"
                + (gap.wallSeconds.map { $0 > gap.end - gap.start + 1 ? ", \(meetingClock($0)) not recorded" : "" } ?? "") + "]",
             isGap: true)
        }
        let rows = (segments + gaps).sorted { $0.start < $1.start }
        return Section {
            ForEach(rows.indices, id: \.self) { index in
                let row = rows[index]
                Text(row.text)
                    .foregroundStyle(row.isGap ? Color.textSecondary : Color.textPrimary)
            }
        } header: {
            Text("Transcript").font(.title3.bold())
        }
        .textSelection(.enabled)
    }

    private func play(_ label: String) async {
        player?.stop()
        playbackError = nil
        defer { if !Task.isCancelled { clipLabel = nil } }
        do {
            let data = try await store.clip(meeting.id, label: label)
            try Task.checkCancellation()
            let audio = try AVAudioPlayer(data: data, fileTypeHint: "com.microsoft.waveform-audio")
            guard audio.play() else {
                playbackError = "Could not play the clip for Speaker \(label)."
                return
            }
            player = audio
        } catch {
            if !Task.isCancelled, let error = APIError.from(error) { playbackError = error.message }
        }
    }

    private func stopClip() {
        clipLabel = nil
        player?.stop()
        player = nil
    }
}

private struct MeetingSpeakerRow: View {
    let label: String
    let speaker: MeetingTranscript.Speaker
    let transcript: MeetingTranscript
    let otherLabels: [String]
    let people: [SpeakerPerson]
    let proposals: [MeetingSpeakerProposal]
    let playbackAllowed: Bool
    let play: () -> Void
    let save: (String) -> Void
    let merge: (String) -> Void
    let decide: (MeetingSpeakerProposal, Bool) -> Void
    /// Rename the known person everywhere (person id, new name).
    let rename: (String, String) -> Void
    /// Forget the known person's voice (person id, anonymise past meetings).
    let forget: (String, Bool) -> Void
    @State private var name = ""
    /// Naming a speaker who already has a name: the same field as for an unknown one.
    @State private var renaming = false
    @State private var renamingPerson = false
    @State private var personName = ""
    @State private var confirmForget = false

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            HStack {
                Text(transcript.displaySpeaker(label)).fontWeight(.medium)
                Text("\(speaker.seconds.formatted(.number.precision(.fractionLength(0...1)))) s")
                    .font(Design.Text.table)
                    .foregroundStyle(Color.textSecondary)
                Spacer()
                if !otherLabels.isEmpty {
                    Menu("Merge into…") {
                        ForEach(otherLabels, id: \.self) { target in
                            Button("\(target) · \(transcript.displaySpeaker(target))") { merge(target) }
                        }
                    }
                    .fixedSize()
                    .accessibilityLabel("Merge Speaker \(label) into another speaker")
                }
            }
            ForEach(proposals) { proposal in
                VStack(alignment: .leading, spacing: Design.Space.s4) {
                    Text("\(proposal.instance) suggests \(proposal.name)").fontWeight(.medium)
                    Text(proposal.why).font(.callout).foregroundStyle(Color.textSecondary)
                    HStack {
                        Button("Confirm \(proposal.name)") { decide(proposal, true) }
                        Button("Reject") { decide(proposal, false) }
                    }
                }
                .padding(Design.Space.s8)
                .background(Color.brand.opacity(0.08), in: RoundedRectangle(cornerRadius: Design.Radius.chip, style: .continuous))
            }
            if let person = speaker.person, let current = speaker.name, !renaming {
                HStack {
                    Button(action: play) { Image(systemName: "play.fill") }
                        .accessibilityLabel("Play clip for \(current)")
                        .disabled(!playbackAllowed || speaker.clips?.isEmpty != false)
                    Spacer()
                    Menu("Change") {
                        Button("Not \(current): name this speaker…") {
                            name = ""
                            renaming = true
                        }
                        Button("Rename \(current) in every meeting…") {
                            personName = current
                            renamingPerson = true
                        }
                        Button("Forget \(current)'s voice…", role: .destructive) { confirmForget = true }
                    }
                    .fixedSize()
                    .accessibilityLabel("Change the name of Speaker \(label)")
                }
                .alert("Rename \(current)", isPresented: $renamingPerson) {
                    TextField("Name", text: $personName)
                    Button("Cancel", role: .cancel) {}
                    Button("Rename") {
                        let trimmed = personName.trimmingCharacters(in: .whitespacesAndNewlines)
                        if !trimmed.isEmpty, trimmed != current { rename(person, trimmed) }
                    }
                } message: {
                    Text("Every meeting that names \(current) shows the new name.")
                }
                .confirmationDialog("Forget \(current)'s voice?", isPresented: $confirmForget, titleVisibility: .visible) {
                    Button("Forget, keep the name in past meetings", role: .destructive) { forget(person, false) }
                    Button("Forget and anonymise past meetings", role: .destructive) { forget(person, true) }
                } message: {
                    Text("No meeting is matched to \(current) again. Text already sent to instances cannot be recalled.")
                }
            }
            if speaker.name == nil || renaming {
                let trimmed = name.trimmingCharacters(in: .whitespacesAndNewlines)
                // The event's invitees first (review 2026-11-27), then everyone the gallery knows.
                let known = Set(people.map { $0.name.lowercased() })
                let invited = transcript.attendees.filter { !known.contains($0.lowercased()) }
                let matches = (invited + people.map(\.name).sorted { $0.localizedStandardCompare($1) == .orderedAscending })
                    .filter { trimmed.isEmpty || $0.localizedCaseInsensitiveContains(trimmed) }
                HStack {
                    Button(action: play) { Image(systemName: "play.fill") }
                        .accessibilityLabel("Play clip for Speaker \(label)")
                        .help(speaker.clips?.isEmpty == false ? "Play speaker clip" : "No clip available")
                        .disabled(!playbackAllowed || speaker.clips?.isEmpty != false)
                    TextField("Name Speaker \(label)", text: $name)
                        .onSubmit {
                            if !trimmed.isEmpty {
                                save(trimmed)
                                renaming = false
                            }
                        }
                    if !people.isEmpty || !transcript.attendees.isEmpty {
                        Menu("Suggestions") {
                            ForEach(matches, id: \.self) { suggestion in
                                Button(suggestion) { name = suggestion }
                            }
                        }
                        .fixedSize()
                        .disabled(matches.isEmpty)
                    }
                    Button("Save") {
                        save(trimmed)
                        renaming = false
                    }
                    .disabled(trimmed.isEmpty)
                    if renaming { Button("Cancel") { renaming = false } }
                }
            }
        }
    }
}

private struct CopyMeetingReference: View {
    let meeting: Meeting

    var body: some View {
        let reference = meeting.chatReference()
        Button("Copy Reference") {
            guard let reference else { return }
            Clipboard.copy(reference)
        }
        .disabled(reference == nil)
        .help(reference == nil ? "File the meeting under an account first." : "Copy a reference to paste into chat.")
    }
}

extension Meeting {
    var displayTitle: String { title.isEmpty ? "Untitled meeting" : title }
}

private extension MeetingTranscript {
    func displaySpeaker(_ label: String) -> String {
        speakers[label]?.name ?? "Speaker \(label) (unknown)"
    }
}

func meetingClock(_ seconds: Double) -> String {
    let value = max(0, Int(exactly: seconds.rounded(.towardZero)) ?? 0)
    return String(format: "%02ld:%02ld:%02ld", value / 3600, value / 60 % 60, value % 60)
}
