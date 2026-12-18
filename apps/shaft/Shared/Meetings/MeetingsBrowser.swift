import SHAFTKit
import SwiftUI

/// Where the meetings are shown, which sets how the list and a meeting sit together.
enum MeetingsLayout: Equatable {
    /// A window of their own (the Mac's Open in New Window): the list beside the meeting, in a split view.
    case window
    /// The main window's detail pane (Mac, iPad), the app's sidebar to its left: the list beside the meeting.
    case pane
    /// A phone's navigation stack: the list, and a meeting pushed over it.
    case stack
    /// A meeting's own tab, showing only that meeting.
    case single(String)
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
    private let openInTab: ((Meeting) -> Void)?
    private let titled: ((String) -> Void)?
    private let controls: () -> Controls
    @State private var store: MeetingsStore
    /// The meetings chosen in the list: one is shown beside it; several are deleted together.
    @State private var selection: Set<String> = []
    /// A tab waits for the list's first answer before saying its meeting is gone.
    @State private var singleListAnswered = false
    /// The meeting pushed over the list (`.stack`).
    @State private var pushed: String?
    @State private var columns = NavigationSplitViewVisibility.all
    @State private var aliases: [String]?
    @State private var accountError: String?
    /// The meetings waiting for the operator to confirm their deletion.
    @State private var deleting: [String]?
    /// The confirmation starts at Whole meeting, voices learned in them included: old meetings swept up by age.
    @State private var deletingWhole = false
    /// The list's filter matches the title, account and status.
    @State private var filter = ""
    @State private var showingIconLegend = false
    @State private var saver = DocumentSaver()
    #if os(iOS)
    @State private var editMode: EditMode = .inactive
    #endif

    init(client: APIClient, layout: MeetingsLayout, refreshID: RefreshID, clipPlaybackAllowed: Bool = true,
         requested: String? = nil, opened: ((String) -> Void)? = nil, stopRecording: (() -> Void)? = nil,
         openInTab: ((Meeting) -> Void)? = nil, titled: ((String) -> Void)? = nil,
         @ViewBuilder controls: @escaping () -> Controls) {
        self.client = client
        self.layout = layout
        self.refreshID = refreshID
        self.clipPlaybackAllowed = clipPlaybackAllowed
        self.requested = requested
        self.opened = opened
        self.stopRecording = stopRecording
        self.openInTab = openInTab
        self.titled = titled
        self.controls = controls
        _store = State(initialValue: MeetingsStore(client: client))
        if case .single(let id) = layout { _selection = State(initialValue: [id]) }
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
            // One saver for the list's menu and the open meeting, held here: a download still on its way when the
            // operator opens another meeting (or goes back on a phone) still reaches the save panel.
            .documentSaver(saver)
            .sheet(isPresented: Binding(get: { deleting != nil }, set: { if !$0 { deleting = nil } })) {
                if let deleting {
                    MeetingsDeleteSheet(meetings: store.meetings.filter { deleting.contains($0.id) }, store: store,
                                        whole: deletingWhole) {
                        self.deleting = nil
                        #if os(iOS)
                        editMode = .inactive
                        #endif
                    }
                }
            }
            #if os(iOS)
            // The toolbar menu closes after selection, so the browser owns the sheet.
            .sheet(isPresented: $showingIconLegend) {
                NavigationStack {
                    ScrollView { iconLegend }
                        .navigationTitle("What the Icons Mean")
                        .navigationBarTitleDisplayMode(.inline)
                        .toolbar {
                            ToolbarItem(placement: .confirmationAction) {
                                Button("Done") { showingIconLegend = false }
                            }
                        }
                }
                .presentationDetents([.medium, .large])
            }
            #endif
            .task { await loadAccounts() }
            .task(id: refreshID) { await refresh() }
            .task(id: store.needsPolling) { await store.poll() }
            .task(id: requested) {
                if case .single = layout { return }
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
                if case .single = layout { return }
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
                    // The list's tasks stop while a meeting covers it: the pushed page polls in its place, or a
                    // meeting being transcribed would stand still on the phone (bug 2026-12-02).
                    detail(id)
                        .task(id: store.needsPolling) { await store.poll() }
                        .toolbar { stopToolbar }
                }
        case .single(let id):
            singleColumn(id)
                .toolbar { stopToolbar }
        }
    }

    private func singleColumn(_ id: String) -> some View {
        let meeting = store.meetings.first { $0.id == id }
        return VStack(spacing: 0) {
            if let error = store.listError {
                MeetingNotice(icon: "exclamationmark.circle.fill", tint: .danger, text: error, actionTitle: "Retry") {
                    Task { await refresh() }
                }
                .disabled(store.loading)
                .padding(Design.Space.s12)
            }
            #if os(macOS)
            if let error = store.actionError { errorLine(error) }
            #endif
            if meeting != nil || (singleListAnswered && store.listError == nil && !store.loading) {
                detailColumn
            } else if store.loading || store.listError == nil {
                ProgressView()
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .onChange(of: meeting?.displayTitle, initial: true) { _, title in
            if let title { titled?(title) }
        }
    }

    private func refresh() async {
        await store.refresh()
        if case .single = layout, !Task.isCancelled, store.listError == nil, !store.loading {
            singleListAnswered = true
            await store.loadProposals()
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

    /// The meetings the filter keeps, newest first.
    private var filtered: [Meeting] {
        let query = filter.trimmingCharacters(in: .whitespaces)
        guard !query.isEmpty else { return store.meetings }
        return store.meetings.filter { meeting in
            [meeting.displayTitle, meeting.account ?? (meeting.needsAccount ? "Needs an account" : "Unfiled"),
             meeting.state == "ready" ? "" : meeting.state, MeetingStatus(meeting)?.label ?? "",
             voicesToName(meeting).map { "\(MeetingStatus.unnamedVoices.label) \($0)" } ?? ""]
                .contains { $0.localizedCaseInsensitiveContains(query) }
        }
    }

    private var list: some View {
        List(selection: $selection) {
            ForEach(MeetingPresentation.sections(filtered), id: \.title) { section in
                Section(section.title) {
                    ForEach(section.meetings) { meeting in
                        row(meeting)
                    }
                }
            }
        }
        .listStyle(.sidebar)
        .scrollContentBackground(.hidden)
        #if os(macOS)
        // The sidebar style painted the chosen row a black slab on the dark canvas: the app's own quiet fill instead,
        // as in the main sidebar.
        .background(QuietListSelection())
        .searchable(text: $filter, placement: .toolbar, prompt: "Filter Meetings")
        #endif
        .contextMenu(forSelectionType: String.self) { ids in
            if ids.count == 1, let id = ids.first, let meeting = store.meetings.first(where: { $0.id == id }) {
                if let openInTab {
                    Button("Open in New Tab") { openInTab(meeting) }
                    Divider()
                }
                if let aliases, !aliases.isEmpty {
                    Menu("File Under") {
                        if meeting.account == nil, let suggestion = meeting.accountSuggestion,
                           aliases.contains(suggestion.account) {
                            Button("File Under \(suggestion.account) (Suggested)") {
                                Task { await store.file(meeting.id, account: suggestion.account, title: nil) }
                            }
                            Divider()
                        }
                        ForEach(aliases, id: \.self) { alias in
                            Button {
                                Task { await store.file(meeting.id, account: alias, title: nil) }
                            } label: {
                                if alias == meeting.account {
                                    Label(alias, systemImage: "checkmark")
                                } else {
                                    Text(alias)
                                }
                            }
                            .disabled(alias == meeting.account)
                        }
                    }
                    .disabled(store.mutating)
                }
                CopyMeetingReference(meeting: meeting)
                CopyMeetingTranscript(id: id, available: meeting.state == "ready" && meeting.hasTranscript == true,
                                      store: store)
                DownloadMeetingTranscript(meeting: meeting,
                                          available: meeting.state == "ready" && meeting.hasTranscript == true,
                                          store: store, saver: saver)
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
                if store.loading && !store.listLoaded {
                    ProgressView()
                } else if store.listError == nil {
                    ContentUnavailableView("No Meetings Yet", systemImage: "waveform",
                                           description: Text("A meeting you record shows here once it is sent."))
                }
            } else if filtered.isEmpty {
                ContentUnavailableView.search(text: filter)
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
        meetingRow(meeting)
            .tag(meeting.id)
            .listRowBackground(RoundedRectangle(cornerRadius: Design.Radius.pill, style: .continuous)
                .fill(selection.contains(meeting.id) ? Color.rowSelected : Color.clear)
                .padding(.horizontal, Design.Space.s8))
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
        // Old meetings by age, done ones only: the same confirmation, starting at the whole meeting. Beside Refresh on
        // the Mac; in the toolbar's ⋯ menu on iPhone and iPad.
        #if os(macOS)
        let placement = ToolbarItemPlacement.primaryAction
        #else
        let placement = ToolbarItemPlacement.secondaryAction
        #endif
        ToolbarItem(placement: placement) {
            Menu {
                ForEach(MeetingPresentation.deleteAges, id: \.label) { age in
                    let old = MeetingPresentation.olderThan(age, store.meetings)
                    Button("\(age.label)… (\(old.count))", role: .destructive) { askDelete(old.map(\.id), whole: true) }
                        .disabled(old.isEmpty)
                }
            } label: {
                Label("Delete Old Meetings", systemImage: "trash")
            }
            .menuOrder(.fixed)
            .help("Delete Old Meetings")
            .disabled(store.meetings.isEmpty || store.mutating)
        }
        ToolbarItem(placement: placement) {
            Button("What the Icons Mean", systemImage: "questionmark.circle") { showingIconLegend = true }
                #if os(macOS)
                .help("What the Icons Mean")
                .popover(isPresented: $showingIconLegend, arrowEdge: .bottom) {
                    iconLegend.frame(width: 340)
                }
                #endif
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

    private func detail(_ id: String) -> some View {
        MeetingDetailLookup(id: id, store: store, saver: saver, aliases: aliases, accountError: accountError,
                            clipPlaybackAllowed: clipPlaybackAllowed, delete: { askDelete([id]) })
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
        askDelete(Array(ids), whole: false)
    }

    private func askDelete(_ ids: [String], whole: Bool) {
        let chosen = Set(ids)
        let ordered = store.meetings.map(\.id).filter(chosen.contains)
        if !ordered.isEmpty {
            deletingWhole = whole
            deleting = ordered
        }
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

    private func voicesToName(_ meeting: Meeting) -> String? {
        guard meeting.state == "ready", let count = meeting.unnamedSpeakers, count > 0 else { return nil }
        return MeetingPresentation.voicesToName(count)
    }

    private func statusColor(_ status: MeetingStatus) -> Color {
        switch status {
        case .failed: .danger
        case .needsAccount, .unnamedVoices: .warning
        case .sending, .waiting, .transcribing: .textSecondary
        case .ready: .textTertiary
        }
    }

    private var iconLegend: some View {
        VStack(alignment: .leading, spacing: Design.Space.s12) {
            ForEach(MeetingStatus.allCases, id: \.self) { status in
                HStack(alignment: .firstTextBaseline, spacing: Design.Space.s8) {
                    Image(systemName: status.symbol)
                        .foregroundStyle(statusColor(status))
                        .frame(width: Design.Space.s20)
                        .accessibilityHidden(true)
                    VStack(alignment: .leading, spacing: Design.Space.s4) {
                        Text(status.label).font(.body.weight(.medium)).foregroundStyle(Color.textPrimary)
                        Text(status.explanation).font(.caption).foregroundStyle(Color.textSecondary)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(Design.Space.s16)
    }

    private func meetingRow(_ meeting: Meeting) -> some View {
        let voices = voicesToName(meeting)
        let status = MeetingStatus(meeting)
        return HStack(alignment: .firstTextBaseline, spacing: Design.Space.s8) {
            // Keep the text aligned even when the server does not supply enough information for an icon.
            Group {
                if status == .sending, let fraction = meeting.uploadFraction {
                    let color = statusColor(.sending)
                    let label = "Sending, \(MeetingPresentation.uploadPercentText(fraction))"
                    ZStack {
                        Circle().stroke(color.opacity(0.25), lineWidth: 2)
                        Circle().trim(from: 0, to: CGFloat(fraction))
                            .stroke(color, style: StrokeStyle(lineWidth: 2, lineCap: .round))
                            .rotationEffect(.degrees(-90))
                    }
                    .frame(width: Design.Space.s20, height: Design.Space.s20)
                    .help(label)
                    .accessibilityElement(children: .ignore)
                    .accessibilityLabel(label)
                } else if let status {
                    let label = voices.map { "\(status.label), \($0)" } ?? status.label
                    Image(systemName: status.symbol)
                        .foregroundStyle(statusColor(status))
                        .help(label)
                        .accessibilityLabel(label)
                } else {
                    Color.clear.frame(height: 0).accessibilityHidden(true)
                }
            }
            .frame(width: Design.Space.s20)
            meetingRowText(meeting, voices: voices)
        }
        .padding(.vertical, Design.Space.s4)
    }

    @ViewBuilder
    private func meetingStates(_ meeting: Meeting, voices: String?, ready: Bool, color: Color) -> some View {
        if !ready {
            Text(meetingStateLabel(meeting)).foregroundStyle(color)
        } else if let account = meeting.account {
            Text(account).foregroundStyle(Color.textSecondary)
        } else if meeting.needsAccount {
            Text("Needs an account").foregroundStyle(Color.warning)
        }
        if let voices {
            Text(voices).foregroundStyle(Color.warning)
        }
        if meeting.account == nil, meeting.accountSuggestion != nil {
            Circle().fill(Color.brand).frame(width: 6, height: 6)
                .accessibilityLabel("Account suggested")
        }
    }

    @ViewBuilder
    private func meetingTrailing(_ meeting: Meeting) -> some View {
        if meeting.audioDeleted != nil {
            Image(systemName: "waveform.slash").foregroundStyle(Color.textTertiary)
                .help("Audio deleted")
                .accessibilityLabel("Audio deleted")
        }
        if let ended = meeting.ended {
            Text(MeetingPresentation.duration(ended.timeIntervalSince(meeting.started)))
                .monospacedDigit()
                .foregroundStyle(Color.textSecondary)
                .fixedSize()
        }
    }

    private func meetingRowText(_ meeting: Meeting, voices: String?) -> some View {
        let color: Color = switch meeting.state {
        case "failed": .danger
        case "ready": .brand
        default: .textSecondary
        }
        // Two lines: the title and when; then the account (or what is under way, for a meeting not ready yet) and how
        // long. "Ready" is the resting state, so it is not said on every row (HIG: show status only when it matters).
        let calendar = Calendar.current
        let recent = calendar.isDateInToday(meeting.started) || calendar.isDateInYesterday(meeting.started)
        let ready = meeting.state == "ready"
        return VStack(alignment: .leading, spacing: 2) {
            HStack(alignment: .firstTextBaseline, spacing: Design.Space.s8) {
                Text(meeting.displayTitle)
                    .font(.body.weight(.medium))
                    .foregroundStyle(Color.textPrimary)
                    .lineLimit(1)
                Spacer(minLength: Design.Space.s8)
                Text(recent ? meeting.started.formatted(date: .omitted, time: .shortened)
                            : meeting.started.formatted(.dateTime.day().month(.abbreviated)))
                    .font(.caption.monospacedDigit())
                    .foregroundStyle(Color.textSecondary)
                    .fixedSize()
            }
            // Side by side where they fit; else the states stack, whole: a narrow list (an iPad's Meetings beside its
            // sidebar) cut both, "Needs an acc…" and "3 voices to na…" (2026-12-15).
            ViewThatFits(in: .horizontal) {
                HStack(spacing: Design.Space.s8) {
                    meetingStates(meeting, voices: voices, ready: ready, color: color)
                    Spacer(minLength: Design.Space.s4)
                    meetingTrailing(meeting)
                }
                HStack(alignment: .top, spacing: Design.Space.s8) {
                    VStack(alignment: .leading, spacing: 2) {
                        meetingStates(meeting, voices: voices, ready: ready, color: color)
                    }
                    Spacer(minLength: Design.Space.s4)
                    meetingTrailing(meeting)
                }
            }
            .font(.caption)
            .lineLimit(1)
            if meeting.state == "failed", let error = meeting.error {
                Text(error).font(.caption).foregroundStyle(Color.danger).lineLimit(2)
            }
        }
    }
}

/// The meeting `id` as the store has it now. Its own view, so its body reads `store.meetings`: a page pushed with
/// navigationDestination is not rebuilt when only the list view's reads change, and a pushed meeting stayed at its
/// first progress, and never showed its transcript once ready, until the operator went back (bug 2026-12-02).
private struct MeetingDetailLookup: View {
    let id: String
    let store: MeetingsStore
    let saver: DocumentSaver
    let aliases: [String]?
    let accountError: String?
    let clipPlaybackAllowed: Bool
    let delete: () -> Void

    var body: some View {
        if let meeting = store.meetings.first(where: { $0.id == id }) {
            MeetingDetail(meeting: meeting, store: store, saver: saver, aliases: aliases, accountError: accountError,
                          clipPlaybackAllowed: clipPlaybackAllowed, delete: delete)
                .id(meeting.id)
        } else {
            ContentUnavailableView("This meeting is no longer here", systemImage: "waveform")
        }
    }
}

/// One meeting, read as a document: its title (edited in place), a line of facts with the account it is filed under,
/// any notice, the speakers, then the transcript by turns of speech. The meeting's actions sit in the toolbar.
private struct MeetingDetail: View {
    let meeting: Meeting
    let store: MeetingsStore
    /// The browser's: it outlives this page, so a download finishing after the operator moved on is still saved.
    let saver: DocumentSaver
    let aliases: [String]?
    let accountError: String?
    let clipPlaybackAllowed: Bool
    /// Ask to delete this meeting (MeetingsDeleteSheet: its audio only, or all of it).
    let delete: () -> Void
    @State private var draftTitle: String?
    @FocusState private var titleFocused: Bool
    @State private var editingVocabulary = false
    @State private var vocabulary = ""
    @State private var others = ""
    @State private var clipLabel: String?
    @State private var playbackError: String?

    private var transcript: MeetingTranscript? {
        guard store.detail?.id == meeting.id else { return nil }
        return store.detail?.transcript
    }

    var body: some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: Design.Space.s16) {
                header
                notices
                if let transcript {
                    if meeting.state == "ready" {
                        speakers(transcript)
                            .padding(.top, Design.Space.s8)
                    }
                    transcriptSection(transcript)
                } else if store.loadingDetail {
                    ProgressView().frame(maxWidth: .infinity)
                }
            }
            .frame(maxWidth: Design.measure, alignment: .leading)
            .padding(Design.Space.gutter)
            .frame(maxWidth: .infinity)
        }
        .background(Color.canvas)
        .toolbar { actions }
        .task(id: meeting.state) { await store.load(meeting.id) }
        .task(id: clipLabel) {
            if let clipLabel { await play(clipLabel) }
        }
        .onDisappear {
            stopClip()
            saveTitle()
        }
        .onChange(of: clipPlaybackAllowed) { if !clipPlaybackAllowed { stopClip() } }
        .onChange(of: meeting.state) { stopClip() }
        .onChange(of: meeting.title) {
            if draftTitle?.trimmingCharacters(in: .whitespacesAndNewlines) == meeting.title { draftTitle = nil }
        }
        .sheet(isPresented: $editingVocabulary) {
            WordsAndPeopleSheet(vocabulary: $vocabulary, others: $others) {
                let count = Int(others.trimmingCharacters(in: .whitespaces))
                Task { await store.reprocess(meeting.id, vocabulary: vocabulary, others: count) }
            }
        }
    }

    @ToolbarContentBuilder
    private var actions: some ToolbarContent {
        ToolbarItem(placement: .primaryAction) {
            CopyMeetingReference(meeting: meeting)
        }
        ToolbarItem(placement: .primaryAction) {
            CopyMeetingTranscript(id: meeting.id, available: meeting.state == "ready" && transcript != nil, store: store)
        }
        #if os(macOS)
        ToolbarItem(placement: .primaryAction) {
            DownloadMeetingTranscript(meeting: meeting, available: meeting.state == "ready" && transcript != nil,
                                      store: store, saver: saver)
        }
        #endif
        ToolbarItem(placement: .primaryAction) {
            Menu {
                #if !os(macOS)
                DownloadMeetingTranscript(meeting: meeting, available: meeting.state == "ready" && transcript != nil,
                                          store: store, saver: saver)
                Divider()
                #endif
                Button("Reprocess", systemImage: "arrow.trianglehead.2.clockwise") {
                    Task { await store.reprocess(meeting.id) }
                }
                .disabled(store.mutating || !canReprocess)
                Button("Words and People…", systemImage: "text.book.closed") {
                    vocabulary = meeting.vocabulary ?? ""
                    others = meeting.others.map(String.init) ?? ""
                    editingVocabulary = true
                }
                .disabled(store.mutating || !canReprocess)
                Divider()
                Button("Delete…", systemImage: "trash", role: .destructive, action: delete)
                    .disabled(store.mutating)
            } label: {
                Label("More", systemImage: "ellipsis.circle")
            }
            .help("Reprocess, words and people, delete")
        }
    }

    /// Processing again needs the audio.
    private var canReprocess: Bool {
        ["ready", "failed"].contains(meeting.state) && meeting.audioDeleted == nil
    }

    // MARK: Header

    private var header: some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            // The title is the heading, renamed in place: saved on Return or when it loses the keyboard, Escape puts
            // the saved one back. No separate Title field and Save button under a second copy of it.
            TextField("Untitled meeting", text: Binding(get: { draftTitle ?? meeting.title }, set: { draftTitle = $0 }))
                .textFieldStyle(.plain)
                .font(.title2.bold())
                .foregroundStyle(Color.textPrimary)
                .focused($titleFocused)
                .onSubmit { saveTitle() }
                .onChange(of: titleFocused) { _, focused in if !focused { saveTitle() } }
                #if os(macOS)
                .onExitCommand {
                    draftTitle = nil
                    titleFocused = false
                }
                #endif
                .help("Rename this meeting")
                .accessibilityLabel("Meeting title")
                .disabled(store.mutating)
            facts
            if meeting.account == nil, let suggestion = meeting.accountSuggestion {
                accountSuggestion(suggestion)
            }
        }
    }

    private func saveTitle() {
        guard let draft = draftTitle else { return }
        let title = draft.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !title.isEmpty, title != meeting.title else {
            draftTitle = nil
            return
        }
        let id = meeting.id
        Task {
            // The draft goes once the title saved is the one typed (spaces trimmed), unless a newer edit came since.
            if await store.rename(id, title: title), draftTitle?.trimmingCharacters(in: .whitespacesAndNewlines) == title {
                draftTitle = nil
            }
        }
    }

    /// When, how long, how it was recorded, and the account it is filed under (a menu: picking one files it).
    private var facts: some View {
        ViewThatFits(in: .horizontal) {
            HStack(spacing: Design.Space.s8) { factItems }
            VStack(alignment: .leading, spacing: Design.Space.s4) { factItems }
        }
        .font(.subheadline)
        .foregroundStyle(Color.textSecondary)
    }

    @ViewBuilder
    private var factItems: some View {
        Label(meeting.started.formatted(date: .abbreviated, time: .shortened), systemImage: "calendar")
            .fixedSize()
        if let ended = meeting.ended {
            Label(MeetingPresentation.duration(ended.timeIntervalSince(meeting.started)), systemImage: "clock")
                .monospacedDigit()
                .fixedSize()
        }
        Label(meeting.mode == "online" ? "Online call" : "In person",
              systemImage: meeting.mode == "online" ? "video" : "person.2")
            .fixedSize()
        accountMenu
    }

    private var accountMenu: some View {
        Menu {
            Picker("Account", selection: Binding(get: { meeting.account ?? "" }, set: { chosen in
                Task { await store.file(meeting.id, account: chosen.isEmpty ? nil : chosen, title: nil) }
            })) {
                Text("Unfiled").tag("")
                if let current = meeting.account, aliases?.contains(current) != true {
                    Text(current).tag(current)
                }
                ForEach(aliases ?? [], id: \.self) { alias in Text(alias).tag(alias) }
            }
            .pickerStyle(.inline)
            Section {
                Text("An unfiled meeting can be read by instances with an unfiled grant.")
            }
        } label: {
            Label(meeting.account ?? "Unfiled", systemImage: meeting.account == nil ? "tray" : "folder")
        }
        .menuStyle(.button)
        .buttonStyle(.bordered)
        .controlSize(.small)
        .fixedSize()
        .disabled(aliases == nil || store.mutating)
        .help(meeting.account.map { "Filed under \($0). Choose another account." }
              ?? "Unfiled: instances with an unfiled grant can read this transcript. Choose an account to file it.")
        .accessibilityLabel("Account: \(meeting.account ?? "Unfiled")")
    }

    private func accountSuggestion(_ suggestion: Meeting.AccountSuggestion) -> some View {
        let evidence = suggestion.people.prefix(3).map { person in
            "\(person.name): \(person.meetings) \(person.meetings == 1 ? "meeting" : "meetings") in \(suggestion.account)"
        }.joined(separator: ", ")
        return HStack(alignment: .center, spacing: Design.Space.s12) {
            Image(systemName: "folder.badge.questionmark").foregroundStyle(Color.brand)
            VStack(alignment: .leading, spacing: 2) {
                Text("File under \(suggestion.account)?").fontWeight(.medium)
                Text(evidence).font(.caption).foregroundStyle(Color.textSecondary)
            }
            Spacer(minLength: Design.Space.s8)
            Button("Dismiss") { Task { await store.dismissAccountSuggestion(meeting.id) } }
                .buttonStyle(.borderless)
            Button("File") { Task { await store.file(meeting.id, account: suggestion.account, title: nil) } }
                .buttonStyle(.borderedProminent)
        }
        .controlSize(.small)
        .padding(Design.Space.s12)
        .background(Color.brand.opacity(0.08), in: RoundedRectangle(cornerRadius: Design.Radius.card, style: .continuous))
        .disabled(store.mutating)
    }

    // MARK: Notices

    /// What the reader must know before the transcript: one quiet banner each, only when it applies.
    @ViewBuilder
    private var notices: some View {
        // A transcript of an incomplete recording says so here, not only in the push (Codex review 2026-11-27).
        if let warnings = meeting.warnings, !warnings.isEmpty {
            MeetingNotice(icon: "exclamationmark.triangle.fill", tint: .warning,
                          text: "The recording is incomplete: " + warnings.joined(separator: "; "))
        }
        if let deleted = meeting.audioDeleted {
            MeetingNotice(icon: "waveform.slash", tint: .textSecondary,
                          text: "Audio deleted \(deleted.formatted(date: .abbreviated, time: .shortened)): the transcript "
                              + "stays, it cannot be processed again.")
        }
        // A failed meeting says why at the top of its page, not only in the list (review 2026-11-27).
        if meeting.state == "failed", let error = meeting.error {
            MeetingNotice(icon: "xmark.octagon.fill", tint: .danger, text: error,
                          actionTitle: canReprocess ? "Reprocess" : nil) {
                Task { await store.reprocess(meeting.id) }
            }
        } else if meeting.state == "processing" {
            MeetingProgressCard(progress: meeting.progress)
        } else if let fraction = meeting.uploadFraction {
            ProgressView(value: fraction) {
                Text(meetingStateLabel(meeting)).monospacedDigit()
            }
            .progressViewStyle(.linear)
            .font(.callout)
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(Design.Space.s12)
            .background(Color.textSecondary.opacity(0.10),
                        in: RoundedRectangle(cornerRadius: Design.Radius.card, style: .continuous))
        } else if meeting.state != "ready" {
            let state = meetingStateLabel(meeting)
            MeetingNotice(icon: "hourglass", tint: .textSecondary,
                          text: state + " The transcript shows here when it is ready.")
        }
        #if os(iOS)
        if let error = store.actionError { MeetingNotice(icon: "exclamationmark.circle.fill", tint: .danger, text: error) }
        #endif
        if let error = store.detailError { MeetingNotice(icon: "exclamationmark.circle.fill", tint: .danger, text: error) }
        if let accountError { MeetingNotice(icon: "exclamationmark.circle.fill", tint: .danger, text: accountError) }
    }

    // MARK: Speakers

    private func speakers(_ transcript: MeetingTranscript) -> some View {
        let labels = transcript.speakers.keys.sorted()
        let unnamed = labels.filter { transcript.speakers[$0]?.name == nil }.count
        // More far-end voices than the invitation has other people: likely one voice split in two. Said, not merged:
        // two people can share one invitation (review 2026-11-27).
        let far = labels.filter { $0.hasPrefix("S") && transcript.speakers[$0]?.name == nil }.count
        let invited = max(0, transcript.attendees.count - 1)
        return VStack(alignment: .leading, spacing: Design.Space.s8) {
            HStack(alignment: .firstTextBaseline) {
                Text("Speakers").font(.headline)
                Text(unnamed == 0 ? "All named" : "\(unnamed) unnamed")
                    .font(.subheadline)
                    .foregroundStyle(Color.textSecondary)
            }
            if let error = store.peopleError {
                MeetingNotice(icon: "exclamationmark.circle.fill", tint: .danger, text: error, actionTitle: "Retry") {
                    Task {
                        await store.loadPeople()
                        await store.loadProposals()
                    }
                }
            }
            if let playbackError { MeetingNotice(icon: "speaker.slash", tint: .danger, text: playbackError) }
            if invited > 0, far > invited, meeting.others == nil {
                Text("The invitation lists \(invited) other \(invited == 1 ? "person" : "people") and the call has \(far) "
                     + "unnamed voices: one may be split in two. Use Merge Into, or Words and People… to give the count.")
                    .font(.callout)
                    .foregroundStyle(Color.textSecondary)
            }
            VStack(spacing: 0) {
                ForEach(Array(labels.enumerated()), id: \.element) { index, label in
                    if let speaker = transcript.speakers[label] {
                        if index > 0 { Divider().padding(.leading, 44) }
                        speakerRow(label, speaker, transcript: transcript, labels: labels)
                    }
                }
            }
            .elevatedBlock()
            .overlay(RoundedRectangle(cornerRadius: Design.Radius.card, style: .continuous)
                .strokeBorder(Color.hairline, lineWidth: 0.5))
        }
        .task {
            await store.loadPeople()
            await store.loadProposals()
        }
    }

    private func speakerRow(_ label: String, _ speaker: MeetingTranscript.Speaker, transcript: MeetingTranscript,
                            labels: [String]) -> some View {
        MeetingSpeakerRow(label: label, speaker: speaker, transcript: transcript,
                          color: SpeakerPalette.color(label, in: labels),
                          otherLabels: labels.filter { $0 != label }, people: store.people,
                          proposals: store.proposals.filter { $0.meeting == meeting.id && $0.speaker == label },
                          playbackAllowed: clipPlaybackAllowed && meeting.audioDeleted == nil,
                          loadingClip: clipLabel == label, playingClip: ReadAloudPlayer.shared.playing == clipID(label),
                          play: { toggleClip(label) },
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

    // MARK: Transcript

    /// The transcript by turns: who spoke (the speaker's colour, as in Speakers) and when, then what they said, at a
    /// reading measure. Gaps in the recording are rules across the page. Selectable, laid out lazily turn by turn.
    private func transcriptSection(_ transcript: MeetingTranscript) -> some View {
        let labels = transcript.speakers.keys.sorted()
        let items = MeetingPresentation.transcriptItems(store.segments, gaps: transcript.recordingGaps)
        return Section {
            ForEach(items.indices, id: \.self) { index in
                switch items[index] {
                case .turn(let speaker, let start, let text):
                    let name = transcript.speakers[speaker]?.name
                    VStack(alignment: .leading, spacing: Design.Space.s4) {
                        HStack(spacing: Design.Space.s8) {
                            Circle().fill(SpeakerPalette.color(speaker, in: labels)).frame(width: 7, height: 7)
                            Text(name ?? "Speaker \(speaker)")
                                .font(.subheadline.weight(.semibold))
                                .foregroundStyle(name == nil ? Color.textSecondary : Color.textPrimary)
                            Text(MeetingPresentation.clock(start))
                                .font(.caption.monospacedDigit())
                                .foregroundStyle(Color.textTertiary)
                        }
                        Text(text)
                            .font(Design.Text.prose)
                            .lineSpacing(Design.Text.lineSpacing)
                            .foregroundStyle(Color.textPrimary)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    .padding(.bottom, Design.Space.s4)
                case .gap(let gap):
                    HStack(spacing: Design.Space.s8) {
                        Rectangle().fill(Color.hairline).frame(height: 1)
                        Label(gapText(gap), systemImage: "waveform.slash")
                            .font(.caption)
                            .foregroundStyle(Color.textSecondary)
                            .fixedSize(horizontal: false, vertical: true)
                        Rectangle().fill(Color.hairline).frame(height: 1)
                    }
                }
            }
        } header: {
            Text("Transcript").font(.headline).padding(.top, Design.Space.s16)
        }
        .textSelection(.enabled)
    }

    private func gapText(_ gap: MeetingTranscript.Gap) -> String {
        let span = gap.end > gap.start
            ? "\(MeetingPresentation.clock(gap.start))–\(MeetingPresentation.clock(gap.end))"
            : MeetingPresentation.clock(gap.start)
        let missed = gap.wallSeconds.flatMap { $0 > gap.end - gap.start + 1 ? ", \(MeetingPresentation.duration($0)) not recorded" : nil }
        return "Gap at \(span): \(gap.reason)\(missed ?? "")"
    }

    // MARK: Clips

    private var clipIDPrefix: String { "meeting-clip/\(meeting.id)/" }

    private func clipID(_ label: String) -> String { clipIDPrefix + label }

    private func toggleClip(_ label: String) {
        if ReadAloudPlayer.shared.playing == clipID(label) {
            stopClip()
        } else {
            ReadAloudRequests.shared.stop()
            playbackError = nil
            clipLabel = label
        }
    }

    private func play(_ label: String) async {
        defer { if !Task.isCancelled, clipLabel == label { clipLabel = nil } }
        do {
            let data = try await store.clip(meeting.id, label: label)
            try Task.checkCancellation()
            guard clipLabel == label else { return }
            ReadAloudPlayer.shared.toggle(id: clipID(label), audio: data) {
                var message = "Could not play the clip for Speaker \(label)."
                #if os(iOS)
                switch IOSAudioUse.shared.owner {
                case .voice: message += " Voice mode is using the audio."
                case .dictation: message += " Dictation is using the audio."
                case .meeting: message += " A recording is using the audio."
                default: break
                }
                #endif
                playbackError = message
            }
        } catch {
            if !Task.isCancelled, clipLabel == label, let error = APIError.from(error) {
                playbackError = error.message
            }
        }
    }

    private func stopClip() {
        clipLabel = nil
        if ReadAloudPlayer.shared.playing?.hasPrefix(clipIDPrefix) == true {
            ReadAloudPlayer.shared.stop()
        }
    }
}

/// A notice above the transcript: an icon in its tint, the text (selectable), and an action when one helps.
private struct MeetingNotice: View {
    let icon: String
    let tint: Color
    let text: String
    var actionTitle: String? = nil
    var action: () -> Void = {}

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: Design.Space.s8) {
            Image(systemName: icon).foregroundStyle(tint)
            Text(text).textSelection(.enabled).frame(maxWidth: .infinity, alignment: .leading)
            if let actionTitle {
                Button(actionTitle, action: action).controlSize(.small)
            }
        }
        .font(.callout)
        .padding(Design.Space.s12)
        .background(tint.opacity(0.10), in: RoundedRectangle(cornerRadius: Design.Radius.card, style: .continuous))
    }
}

private struct MeetingProgressCard: View {
    let progress: Meeting.Progress?
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    private var accessibilityProgress: String {
        guard let progress else { return "Starting…" }
        let percent = MeetingPresentation.transcriptionPercent(progress.fraction)
        let eta = MeetingPresentation.transcriptionETA(progress.etaSeconds, abbreviated: false)
        return ["\(percent) percent", eta].compactMap { $0 }.joined(separator: ", ")
    }

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            Text(MeetingPresentation.transcriptionLabel(progress))
                .monospacedDigit()
            ProgressView(value: progress?.fraction)
                .progressViewStyle(.linear)
                .animation(reduceMotion ? nil : .easeInOut(duration: 0.3), value: progress?.fraction)
                .accessibilityLabel("Transcription progress")
                .accessibilityValue(accessibilityProgress)
            if let progress {
                let stage = MeetingPresentation.transcriptionStage(progress.stage)
                let eta = MeetingPresentation.transcriptionETA(progress.etaSeconds)
                Text([stage, eta].compactMap { $0 }.joined(separator: " · "))
                    .foregroundStyle(Color.textSecondary)
            } else {
                Text("Starting…").foregroundStyle(Color.textSecondary)
            }
        }
        .font(.callout)
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(Design.Space.s12)
        .background(Color.textSecondary.opacity(0.10),
                    in: RoundedRectangle(cornerRadius: Design.Radius.card, style: .continuous))
    }
}

/// Names and terms the transcription should spell as written, and how many people spoke besides the operator: the
/// meeting is processed again with them. A sheet (HIG: input with explanation belongs in a sheet, not an alert).
private struct WordsAndPeopleSheet: View {
    @Binding var vocabulary: String
    @Binding var others: String
    let reprocess: () -> Void
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    TextField("Names and terms", text: $vocabulary, prompt: Text("Foresight, BPER, Patricia"),
                              axis: .vertical)
                        .lineLimit(2...4)
                    TextField("People besides you", text: $others, prompt: Text("Any"))
                } footer: {
                    Text("Names and terms this meeting uses, comma-separated: the transcription spells them as written. "
                         + "How many people spoke besides you: no more voices than that are told apart. The meeting is "
                         + "processed again with them.")
                }
            }
            .formStyle(.grouped)
            .navigationTitle("Words and People")
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Reprocess") {
                        reprocess()
                        dismiss()
                    }
                }
            }
        }
        #if os(macOS)
        .frame(width: 440, height: 300)
        #else
        .presentationDetents([.medium])
        #endif
    }
}

/// A colour per voice, the same in Speakers and in the transcript, so the eye ties a turn to its speaker.
enum SpeakerPalette {
    private static let colors: [Color] = [.blue, .orange, .teal, .purple, .pink, .indigo, .mint, .brown]

    static func color(_ label: String, in labels: [String]) -> Color {
        colors[(labels.firstIndex(of: label) ?? 0) % colors.count]
    }
}

/// One voice on one line: play its clip, its colour, its name (or "Speaker S1") and how long it spoke; Name… for one
/// not named yet; the rest (another name, rename everywhere, merge, forget) in its More menu. An instance's proposed
/// name sits under it, to confirm or reject.
private struct MeetingSpeakerRow: View {
    let label: String
    let speaker: MeetingTranscript.Speaker
    let transcript: MeetingTranscript
    let color: Color
    let otherLabels: [String]
    let people: [SpeakerPerson]
    let proposals: [MeetingSpeakerProposal]
    let playbackAllowed: Bool
    let loadingClip: Bool
    let playingClip: Bool
    let play: () -> Void
    let save: (String) -> Void
    let merge: (String) -> Void
    let decide: (MeetingSpeakerProposal, Bool) -> Void
    /// Rename the known person everywhere (person id, new name).
    let rename: (String, String) -> Void
    /// Forget the known person's voice (person id, anonymise past meetings).
    let forget: (String, Bool) -> Void
    @State private var naming = false
    @State private var renamingPerson = false
    @State private var personName = ""
    @State private var confirmForget = false

    private var hasClip: Bool { speaker.clips?.isEmpty == false }
    private var clipActionLabel: String {
        "\(playingClip ? "Stop" : "Play") clip for \(speaker.name ?? "Speaker \(label)")"
    }

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            HStack(spacing: Design.Space.s12) {
                Button(action: play) {
                    Group {
                        if loadingClip {
                            ProgressView().controlSize(.small)
                        } else {
                            Image(systemName: playingClip ? "stop.circle.fill" : "play.circle.fill").imageScale(.large)
                        }
                    }
                    #if os(iOS)
                    .frame(width: 44, height: 44)
                    .contentShape(Rectangle())
                    #endif
                }
                .buttonStyle(.borderless)
                #if os(iOS)
                .padding(.horizontal, -Design.Space.s12)  // Use the row inset and gap around the icon for the tap area.
                #else
                .frame(width: 20)
                #endif
                .disabled(!playbackAllowed || !hasClip)
                .help(hasClip ? clipActionLabel : "No clip available")
                .accessibilityLabel(clipActionLabel)
                Circle().fill(color).frame(width: 8, height: 8)
                if let current = speaker.name {
                    Text(current).fontWeight(.medium).foregroundStyle(Color.textPrimary)
                    Text(label).font(.caption.monospaced()).foregroundStyle(Color.textTertiary)
                } else {
                    Text("Speaker \(label)").foregroundStyle(Color.textSecondary)
                }
                Text(MeetingPresentation.duration(speaker.seconds))
                    .font(.caption.monospacedDigit())
                    .foregroundStyle(Color.textSecondary)
                Spacer(minLength: Design.Space.s8)
                if speaker.name == nil {
                    Button("Name…") { naming = true }
                        .controlSize(.small)
                        .accessibilityLabel("Name Speaker \(label)")
                }
                if speaker.person != nil || !otherLabels.isEmpty {
                    more
                }
            }
            .popover(isPresented: $naming, arrowEdge: .bottom) {
                SpeakerNamingPopover(label: label, current: speaker.name, transcript: transcript, people: people) { name in
                    save(name)
                    naming = false
                } cancel: { naming = false }
            }
            ForEach(proposals) { proposal in
                HStack(alignment: .firstTextBaseline, spacing: Design.Space.s8) {
                    Image(systemName: "sparkles").foregroundStyle(Color.brand)
                    VStack(alignment: .leading, spacing: 2) {
                        Text("\(proposal.instance) suggests \(proposal.name)").fontWeight(.medium)
                        Text(proposal.why).font(.caption).foregroundStyle(Color.textSecondary)
                    }
                    Spacer(minLength: Design.Space.s8)
                    Button("Reject") { decide(proposal, false) }.buttonStyle(.borderless)
                    Button("Confirm") { decide(proposal, true) }.buttonStyle(.borderedProminent)
                        .accessibilityLabel("Confirm \(proposal.name)")
                }
                .controlSize(.small)
                .padding(Design.Space.s8)
                .background(Color.brand.opacity(0.08), in: RoundedRectangle(cornerRadius: Design.Radius.pill, style: .continuous))
                .padding(.leading, 32)
            }
        }
        .padding(.horizontal, Design.Space.s12)
        .padding(.vertical, Design.Space.s8)
    }

    private var more: some View {
        Menu {
            if speaker.person != nil, let current = speaker.name {
                Button("Not \(current): Name This Speaker…") { naming = true }
                Button("Rename \(current) in Every Meeting…") {
                    personName = current
                    renamingPerson = true
                }
            }
            if !otherLabels.isEmpty {
                Menu("Merge Into") {
                    ForEach(otherLabels, id: \.self) { target in
                        Button(transcript.speakers[target]?.name.map { "\($0) (\(target))" } ?? "Speaker \(target)") {
                            merge(target)
                        }
                    }
                }
            }
            if let current = speaker.name, speaker.person != nil {
                Divider()
                Button("Forget \(current)'s Voice…", role: .destructive) { confirmForget = true }
            }
        } label: {
            Label("More for Speaker \(label)", systemImage: "ellipsis.circle")
                .labelStyle(.iconOnly)
        }
        .menuStyle(.button)
        .buttonStyle(.borderless)
        .menuIndicator(.hidden)
        .fixedSize()
        .alert("Rename \(speaker.name ?? "")", isPresented: $renamingPerson) {
            TextField("Name", text: $personName)
            Button("Cancel", role: .cancel) {}
            Button("Rename") {
                let trimmed = personName.trimmingCharacters(in: .whitespacesAndNewlines)
                if let person = speaker.person, !trimmed.isEmpty, trimmed != speaker.name { rename(person, trimmed) }
            }
        } message: {
            Text("Every meeting that names \(speaker.name ?? "this person") shows the new name.")
        }
        .confirmationDialog("Forget \(speaker.name ?? "this person")'s voice?", isPresented: $confirmForget,
                            titleVisibility: .visible) {
            if let person = speaker.person {
                Button("Forget, keep the name in past meetings", role: .destructive) { forget(person, false) }
                Button("Forget and anonymise past meetings", role: .destructive) { forget(person, true) }
            }
        } message: {
            Text("No meeting is matched to \(speaker.name ?? "them") again. Text already sent to instances cannot be recalled.")
        }
    }
}

/// Naming a voice: the field, then the event's invitees and everyone the gallery knows, narrowed as you type; a click on
/// one names the speaker at once.
private struct SpeakerNamingPopover: View {
    let label: String
    let current: String?
    let transcript: MeetingTranscript
    let people: [SpeakerPerson]
    let save: (String) -> Void
    let cancel: () -> Void
    @State private var name = ""
    @FocusState private var focused: Bool

    var body: some View {
        let trimmed = name.trimmingCharacters(in: .whitespacesAndNewlines)
        // The event's invitees first (review 2026-11-27), then everyone the gallery knows.
        let known = Set(people.map { $0.name.lowercased() })
        let invited = transcript.attendees.filter { !known.contains($0.lowercased()) }
        let matches = (invited + people.map(\.name).sorted { $0.localizedStandardCompare($1) == .orderedAscending })
            .filter { $0 != current && (trimmed.isEmpty || $0.localizedCaseInsensitiveContains(trimmed)) }
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            Text(current.map { "Who is it, if not \($0)?" } ?? "Name Speaker \(label)").font(.headline)
            TextField("Name", text: $name)
                .textFieldStyle(.roundedBorder)
                .focused($focused)
                .onSubmit { if !trimmed.isEmpty { save(trimmed) } }
            if !matches.isEmpty {
                ScrollView {
                    VStack(alignment: .leading, spacing: 0) {
                        ForEach(matches.prefix(12), id: \.self) { suggestion in
                            Button { save(suggestion) } label: {
                                HStack {
                                    Text(suggestion)
                                    Spacer()
                                    if invited.contains(suggestion) {
                                        Text("Invited").font(.caption).foregroundStyle(Color.textSecondary)
                                    }
                                }
                                .padding(.vertical, Design.Space.s4)
                                .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)
                        }
                    }
                }
                .frame(maxHeight: 180)
            }
            HStack {
                Spacer()
                Button("Cancel", action: cancel).keyboardShortcut(.cancelAction)
                Button("Save") { save(trimmed) }
                    .keyboardShortcut(.defaultAction)
                    .buttonStyle(.borderedProminent)
                    .disabled(trimmed.isEmpty)
            }
        }
        .padding(Design.Space.s12)
        .frame(width: 280)
        .presentationCompactAdaptation(.popover)
        .onAppear { focused = true }
    }
}

private struct CopyMeetingReference: View {
    let meeting: Meeting

    var body: some View {
        let reference = meeting.chatReference()
        Button {
            guard let reference else { return }
            Clipboard.copy(reference)
        } label: {
            Label("Copy Reference", systemImage: "doc.on.doc")
        }
        .disabled(reference == nil)
        .help(reference == nil ? "File the meeting under an account first." : "Copy a reference to paste into chat.")
    }
}

private struct CopyMeetingTranscript: View {
    let id: String
    let available: Bool
    let store: MeetingsStore

    var body: some View {
        Button("Copy Transcript", systemImage: "doc.on.clipboard") {
            Task {
                if let markdown = await store.copyTranscript(id) { Clipboard.copy(markdown) }
            }
        }
        .disabled(!available || store.copyingTranscript)
        .help("Copy the full transcript as Markdown.")
    }
}

private struct DownloadMeetingTranscript: View {
    let meeting: Meeting
    let available: Bool
    let store: MeetingsStore
    let saver: DocumentSaver

    var body: some View {
        Button("Download Transcript…", systemImage: "arrow.down.doc") {
            let id = meeting.id
            let filename = MeetingPresentation.transcriptFilename(title: meeting.title, started: meeting.started)
            Task {
                if let text = await store.transcriptText(id) {
                    saver.save(Data(text.utf8), name: filename)
                }
            }
        }
        .disabled(!available || store.downloadingTranscript)
        .help("Save the transcript as a text file.")
    }
}

extension Meeting {
    var displayTitle: String { title.isEmpty ? "Untitled meeting" : title }
}

/// What a meeting not ready yet is doing, said the same in its row and on its page.
func meetingStateLabel(_ meeting: Meeting) -> String {
    switch meeting.state {
    case "uploading": meeting.uploadFraction.map { "Sending… \(MeetingPresentation.uploadPercentText($0))" } ?? "Sending…"
    case "queued": "Waiting to be transcribed…"
    case "processing": MeetingPresentation.transcriptionLabel(meeting.progress)
    case "failed": "Failed"
    default: meeting.state.capitalized
    }
}

func meetingClock(_ seconds: Double) -> String {
    let value = max(0, Int(exactly: seconds.rounded(.towardZero)) ?? 0)
    return String(format: "%02ld:%02ld:%02ld", value / 3600, value / 60 % 60, value % 60)
}
