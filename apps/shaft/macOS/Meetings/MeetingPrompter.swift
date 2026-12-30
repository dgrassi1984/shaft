import AppKit
import Observation
import SHAFTKit
import SwiftUI

/// Suggests recording a meeting in a small floating panel, behind two settings that are off until the operator turns
/// them on (Settings → Meetings): a meeting with other people on the operator's calendars, from a minute before it
/// starts (the server reads the calendars, §20.7), and a call app that has held the microphone for a few seconds
/// (`MeetingCallDetector`). Each meeting and each call is suggested once; nothing is suggested while a recording is
/// under way. Recording starts only from the panel's Record button, the operator's own click (or Join & Record, shown
/// for a calendar meeting with a join link: it opens the link, then records).
@MainActor
@Observable
final class MeetingPrompter {
    enum Suggestion: Equatable {
        case calendar(UpcomingMeeting)
        case call(CallApp)
    }

    static let calendarKey = "meetings.suggestCalendar"
    static let callsKey = "meetings.suggestCalls"
    private static let askedKey = "meetings.suggestedEvents"
    /// How often the microphone and the clock are checked, and the calendars read (at most).
    private static let tick: TimeInterval = 2
    private static let calendarEvery: TimeInterval = 120

    private(set) var shown: Suggestion?
    /// Why Record did not start, shown in the panel in place of its question.
    private(set) var problem: String?

    @ObservationIgnored private let recorder: MeetingRecorder
    @ObservationIgnored private let client: @MainActor () -> APIClient?
    @ObservationIgnored private let defaults: UserDefaults
    @ObservationIgnored private var watch = CallWatch()
    @ObservationIgnored private let callApps = BackgroundReading { MeetingCallDetector.appsHoldingMicrophone() }
    /// A call that became one while a calendar meeting was suggested: suggested in its turn if that one leaves unanswered.
    @ObservationIgnored private var callAside: CallApp?
    @ObservationIgnored private var events: [UpcomingMeeting] = []
    @ObservationIgnored private var fetched: Date?
    @ObservationIgnored private var fetching = false
    @ObservationIgnored private var timer: Timer?
    @ObservationIgnored private lazy var panel = MeetingPromptPanel { [unowned self] in NSHostingView(rootView: MeetingPromptView(prompter: self)) }
    /// Set by a dev run's drive script: a suggestion drawn as is, never replaced or taken down by the checks.
    @ObservationIgnored var pinned = false

    init(recorder: MeetingRecorder, client: @escaping @MainActor () -> APIClient?, defaults: UserDefaults = .standard) {
        self.recorder = recorder
        self.client = client
        self.defaults = defaults
    }

    private var suggestsCalendar: Bool { defaults.bool(forKey: Self.calendarKey) }
    private var suggestsCalls: Bool { defaults.bool(forKey: Self.callsKey) }

    func start() {
        guard timer == nil else { return }
        let timer = Timer(timeInterval: Self.tick, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.check(at: Date()) }
        }
        timer.tolerance = 0.5
        self.timer = timer
        RunLoop.main.add(timer, forMode: .common)
    }

    private func check(at now: Date) {
        guard !pinned else { return }
        if recorder.isRecording {
            // A recording, from the panel or started some other way, answers the suggestion and the call it records.
            if shown != nil { hide() }
            watch.markInCall(at: now)
            return
        }
        if recorder.starting { return }   // the panel's Record under way: its outcome decides what the panel shows
        if suggestsCalls {
            // Sampled while a suggestion is shown too: the call a calendar suggestion leads to is not suggested again,
            // unless that suggestion leaves unanswered while the call goes on.
            // Dated when it was read: the same reading seen twice is not a microphone held for longer.
            let held = callApps.reading(at: now.timeIntervalSinceReferenceDate)
            if let app = watch.sample(held.value, at: Date(timeIntervalSinceReferenceDate: held.at)) {
                if shown == nil { show(.call(app)) } else { callAside = app }
            }
            if !watch.inCall { callAside = nil }
            if case .call = shown, problem == nil, !watch.inCall { hide() }
        } else {
            watch = CallWatch()   // turned on again later, a call under way then is a new one
            callAside = nil
            if case .call = shown { hide() }
        }
        if suggestsCalendar {
            refreshEvents(at: now)
            if case .calendar(let event) = shown, problem == nil, !MeetingPromptRules.stillDue(event, at: now) {
                hide()
                if let app = callAside { callAside = nil; show(.call(app)) }
            }
            if shown == nil, let event = MeetingPromptRules.due(events, at: now, asked: Set(asked(at: now).keys)) {
                markAsked([event.key], at: now)
                show(.calendar(event))
            }
        } else if case .calendar = shown {
            hide()
        }
    }

    /// The calendars read again every two minutes, only while the Mac is paired; a failure keeps what was read. A
    /// meeting shown that the calendars no longer hold (cancelled, declined, moved away) leaves the screen.
    private func refreshEvents(at now: Date) {
        guard !fetching, fetched.map({ now.timeIntervalSince($0) >= Self.calendarEvery }) ?? true,
              let client = client() else { return }
        fetching = true
        fetched = now
        Task { [weak self] in
            let events = try? await client.upcomingMeetings()
            guard let self else { return }
            fetching = false
            guard let events else { return }
            self.events = events
            if case .calendar(let event) = shown, problem == nil, !pinned {
                if let fresh = events.first(where: { $0.key == event.key }) {
                    if fresh != event { shown = .calendar(fresh) }
                } else {
                    hide()
                }
            }
        }
    }

    private func asked(at now: Date) -> [String: Date] {
        let stored = defaults.dictionary(forKey: Self.askedKey) as? [String: Date] ?? [:]
        return MeetingPromptRules.pruned(stored, at: now)
    }

    private func markAsked(_ keys: [String], at now: Date) {
        var asked = asked(at: now)
        for key in keys { asked[key] = now }
        defaults.set(asked, forKey: Self.askedKey)
    }

    func show(_ suggestion: Suggestion) {
        shown = suggestion
        problem = nil
        panel.present()
    }

    private func hide() {
        shown = nil
        problem = nil
        panel.close()
    }

    /// The panel's Join & Record, for a calendar meeting with a join link: the link the button was drawn with opens in
    /// its app (Zoom, Teams, Webex where installed, else the browser), then Record as below. A link that does not open
    /// records nothing: the panel says so.
    func joinAndRecord(_ url: URL) {
        guard !recorder.starting, !recorder.isRecording, problem == nil else { return }   // a second click
        Task {
            do {
                try await joinAndRecord(url)
            } catch {
                problem = error.localizedDescription
                panel.present()
            }
        }
    }

    /// Calendar reports a failed join or recording in its own alert.
    func joinAndRecord(_ url: URL) async throws {
        guard !recorder.starting, !recorder.isRecording else {
            throw CalendarActionError.recording("A meeting recording is already in progress.")
        }
        guard NSWorkspace.shared.open(url) else { throw CalendarActionError.joinLink }
        answered()
        try await startRecording()
    }

    /// The panel's Record: an online recording, as Record Online Meeting (⇧⌘R). The panel stays until it started,
    /// or says why it did not (until OK, a recording started another way, or its switch turned off).
    func record() {
        guard !recorder.starting, !recorder.isRecording else { return }   // a second click while the first starts
        answered()
        Task {
            do {
                try await startRecording()
            } catch {
                problem = error.localizedDescription
                panel.present()
            }
        }
    }

    private func startRecording() async throws {
        await recorder.start(online: true)
        guard recorder.isRecording else {
            if case .failed(let message) = recorder.phase { throw CalendarActionError.recording(message) }
            throw CalendarActionError.recording("Could not start recording.")
        }
        hide()
    }

    /// Not Now, or OK after a problem.
    func dismiss() {
        answered()
        pinned = false
        hide()
    }

    /// A call answered also answers the calendar meeting it is likely to be, and the other way round.
    private func answered() {
        let now = Date()
        watch.markInCall(at: now)
        callAside = nil
        markAsked(MeetingPromptRules.answeredWith(events, at: now).map(\.key), at: now)
    }
}

/// The floating panel: top right of the screen in use, over every space and full-screen app, never taking the
/// keyboard or bringing SHAFT forward (a non-activating panel), so the call in front keeps it.
@MainActor
final class MeetingPromptPanel {
    static let title = "Meeting Suggestion"
    #if DEBUG
    /// A dev run's drive script: the panel at its place but under the desktop picture, where `screencapture -l`
    /// draws it and the operator sees nothing.
    static var underDesktop = false
    #endif
    private let content: () -> NSView
    /// Room left above, for a panel that can be up with another.
    private let drop: CGFloat
    private var panel: NSPanel?

    init(drop: CGFloat = 0, content: @escaping () -> NSView) {
        self.drop = drop
        self.content = content
    }

    func present() {
        let panel = self.panel ?? make()
        self.panel = panel
        panel.layoutIfNeeded()
        let size = panel.contentView?.fittingSize ?? NSSize(width: 360, height: 120)
        if let screen = NSScreen.main ?? NSScreen.screens.first {
            let frame = screen.visibleFrame
            panel.setFrame(NSRect(x: frame.maxX - size.width - 16, y: frame.maxY - size.height - 16 - drop,
                                  width: size.width, height: size.height), display: true)
        }
        #if DEBUG
        if Self.underDesktop {
            panel.level = NSWindow.Level(rawValue: Int(CGWindowLevelForKey(.desktopWindow)) - 1)
            panel.orderBack(nil)
            return
        }
        #endif
        panel.orderFrontRegardless()
    }

    func close() {
        panel?.orderOut(nil)
    }

    private func make() -> NSPanel {
        let panel = NSPanel(contentRect: NSRect(x: 0, y: 0, width: 360, height: 120),
                            styleMask: [.nonactivatingPanel, .borderless, .fullSizeContentView],
                            backing: .buffered, defer: true)
        panel.title = Self.title
        panel.isFloatingPanel = true
        panel.level = .floating
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
        panel.hidesOnDeactivate = false
        panel.becomesKeyOnlyIfNeeded = true
        panel.isReleasedWhenClosed = false
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = true
        panel.isMovableByWindowBackground = true
        panel.contentView = content()
        return panel
    }
}

struct MeetingPromptView: View {
    let prompter: MeetingPrompter

    var body: some View {
        HStack(alignment: .top, spacing: 12) {
            Image(systemName: "waveform.circle.fill")
                .font(.system(size: 30))
                .foregroundStyle(.white, .red)
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 4) {
                Text(headline)
                    .font(.headline)
                    .lineLimit(2)
                    .fixedSize(horizontal: false, vertical: true)
                Text(detail)
                    .font(.subheadline)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
                if prompter.problem == nil {
                    Text("Tell the people in the meeting that you are recording.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                HStack(spacing: 8) {
                    Spacer()
                    if prompter.problem == nil {
                        Button("Not Now") { prompter.dismiss() }
                            .keyboardShortcut(.cancelAction)
                        if let joinURL {
                            Button("Record") { prompter.record() }
                            Button("Join & Record") { prompter.joinAndRecord(joinURL) }
                                .buttonStyle(.borderedProminent)
                                .tint(.red)
                        } else {
                            Button("Record") { prompter.record() }
                                .buttonStyle(.borderedProminent)
                                .tint(.red)
                        }
                    } else {
                        Button("OK") { prompter.dismiss() }
                    }
                }
                .controlSize(.regular)
                .padding(.top, 6)
            }
        }
        .padding(14)
        .frame(width: 360, alignment: .leading)
        .glassEffect(.regular, in: RoundedRectangle(cornerRadius: Design.Radius.chip, style: .continuous))
        .accessibilityElement(children: .contain)
        .accessibilityLabel(headline)
    }

    /// A calendar meeting's join link: Join & Record is then the main button, Record beside it.
    private var joinURL: URL? {
        if case .calendar(let event) = prompter.shown { return event.joinURL }
        return nil
    }

    private var headline: String {
        if prompter.problem != nil { return "The recording did not start" }
        switch prompter.shown {
        case .calendar(let event): return "Record “\(event.title)”?"
        case .call: return "Record this call?"
        case nil: return ""
        }
    }

    private var detail: String {
        if let problem = prompter.problem { return problem }
        switch prompter.shown {
        case .calendar(let event):
            let time = event.start.formatted(date: .omitted, time: .shortened)
            return event.start > Date() ? "Starts at \(time) · \(event.account)" : "Started at \(time) · \(event.account)"
        case .call(let app):
            return "\(app.name) is using the microphone."
        case nil:
            return ""
        }
    }
}
