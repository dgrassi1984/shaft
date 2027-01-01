import Observation
import PhotosUI
import SHAFTKit
import SwiftUI
#if os(iOS)
import UIKit
#endif

/// Voice mode for one instance: what runs it, apart from how it is drawn. It asks for a voice
/// first when the instance has none for the language, builds and starts the session (`VoiceSetup`), turns a start
/// failure into a problem with its fix, and swaps the session when the language changes.
///
/// A session ends only through `close()` (End, the screen closing, the chat changing, the car disconnecting) or a
/// language switch: nothing here follows the app's phase, so the app going to the background or the iPhone locking
/// keeps it talking.
///
/// One model talks at a time (the audio is claimed once): the iPhone's voice screen and CarPlay share the one that is
/// open (`open(instance:cid:)`), so voice mode started on the phone carries on in the car and the other way round.
@MainActor
@Observable
final class VoiceScreenModel {
    enum Phase: Equatable {
        /// Looking up the instance's voice for the language.
        case checking
        /// It has none for the language and none was declined here: "Choose a voice for <instance>" first.
        case choosingVoice
        /// Permissions, the audio, the voice.
        case starting
        /// The language's speech model, on the operator's tap.
        case downloading(VoiceLanguage)
        case running
        case problem(VoiceStartProblem)
    }

    let client: APIClient
    var draftOwner: InstancesStore?
    let instance: String
    /// The thread voice mode was started from: its turns go there (nil: the current chat).
    let cid: String?
    private(set) var language: VoiceLanguage
    private(set) var phase: Phase = .checking
    /// The running session: set once it started, cleared as it ends.
    private(set) var session: VoiceSession?
    /// Bumped by every start, switch and close: a start that finds it moved on ends the session it made, so a session
    /// being started is never ended halfway (its microphone would open after the end).
    private var generation = 0
    private var stopping: Task<Void, Never>?
    private var began = false
    @ObservationIgnored private var openedAt: TimeInterval?
    private(set) var startedAt: Date?
    private(set) var photoRequestChat: ChatStore?
    private var requestsFrom: Date?
    private var dismissedPhotoRequests: Set<String> = []
    private var dismissedQuestions: Set<String> = []

    func followPhotoRequests(in chat: ChatStore) {
        guard photoRequestChat !== chat else { return }
        photoRequestChat = chat
        requestsFrom = TalkPhotoRequest.start(in: chat.feed)
        dismissedPhotoRequests.formUnion(TalkPhotoRequest.shown(in: chat.feed))
        dismissedQuestions.formUnion(chat.feed.map { FeedRows.waitingQuestions($0).compactMap(\.file) } ?? [])
        session?.photoRequestChat = chat
    }

    /// The questions asked since Talk opened and still waiting for a tap, oldest first: shown on the iPhone's voice
    /// screen, which covers the chat. Nothing said aloud answers one.
    var questions: [SentItem] {
        guard let chat = photoRequestChat, chat.confirmed, let startedAt else { return [] }
        return chat.questionAnswers.open(in: chat.feed, since: requestsFrom ?? startedAt, except: dismissedQuestions)
    }

    /// Put aside here: it goes on waiting in the chat.
    func dismissQuestion(_ question: SentItem) {
        if let file = question.file { dismissedQuestions.insert(file) }
    }

    /// The chat's questions, settled or not, and those whose answer is being sent.
    var settledQuestions: [String: Bool] {
        photoRequestChat.map { $0.questionAnswers.settled(in: $0.feed) } ?? [:]
    }

    var questionsBeingAnswered: Set<String> {
        Set(photoRequestChat?.questionAnswers.pending.filter(\.value.sending).keys.map { $0 } ?? [])
    }

    /// A card answered while Talk is open, by tap here or on another device: the reply it starts is spoken. In Main only
    /// an answer from here starts one (`ChatStore.talking`); another device's waits for the next cycle.
    func questionsSettled(from old: [String: Bool], to new: [String: Bool]) {
        guard let chat = photoRequestChat else { return }
        let settled = new.filter { $0.value && old[$0.key] == false }.keys
        guard settled.contains(where: { chat.ref != .from || chat.questionAnswers.pending[$0]?.startsReply == true }) else { return }
        session?.cardAnswered()
    }

    var photoRequests: [TalkPhotoRequest] {
        guard let chat = photoRequestChat, chat.confirmed, let startedAt else { return [] }
        let since = requestsFrom ?? startedAt
        return (chat.content?.items ?? []).compactMap { TalkPhotoRequest(item: $0, since: since) }
            .filter { !dismissedPhotoRequests.contains($0.file) && chat.canAnswerPhotoRequest($0.file) }
    }

    /// Reading the chosen file takes a moment: the request may have closed, or Talk ended, before it was ready.
    func sendChosenPhoto(_ photo: (bytes: Data, name: String)?, for request: TalkPhotoRequest, in session: VoiceSession?) {
        let problem: String
        if let session, session === self.session, photoRequests.contains(request) {
            if let photo, let jpeg = SharedImage.cameraJPEG(photo.bytes) {
                let name = (photo.name as NSString).deletingPathExtension + ".jpg"
                if session.answerPhotoRequest(request.file, data: jpeg, name: name, shot: photo.bytes,
                                              original: { nil }) { return }
                problem = String(localized: "Could not attach the photo")
            } else {
                problem = String(localized: "Could not read the photo.", table: "PhotoRequest")
            }
        } else {
            problem = String(localized: "The photo was not sent: its request had closed.", table: "PhotoRequest")
        }
        photoRequestChat?.attachFailed(problem)
    }

    func dismissPhotoRequest(_ request: TalkPhotoRequest) {
        dismissedPhotoRequests.insert(request.file)
    }

    @ObservationIgnored var onReplyEnd: (@MainActor () -> Void)?
    private var logSurface: UXSurface? { inCar || shownInCar ? .carplay : nil }
    /// Closed for good (End anywhere, the screen or the car gone): whatever shows it lets go.
    private(set) var closed = false
    /// Started from CarPlay: nothing is asked that needs the iPhone's screen. A missing voice for the language is not
    /// asked for (the system voice speaks, and says so, without that being remembered as the choice), and a permission
    /// not yet given is a problem to fix on the iPhone rather than a prompt nobody in the car can answer.
    let inCar: Bool

    /// CarPlay shows it: the iPhone's voice screen going away (another chat opened) does not end it there.
    var shownInCar = false {
        didSet { session?.shownInCar = shownInCar }
    }
    /// Your turn is sent when you pause; off, only Send sends it. This device's setting, switched live from the car's
    /// bar, the iPhone's voice settings or the Mac's.
    private(set) var autoSend = VoicePreferences.tuning().autoSend
    private var idleS = VoicePreferences.tuning().idleS

    /// The model that began and is not closed yet (weak: whoever shows it holds it).

    private static weak var current: VoiceScreenModel?
    private static var pendingSessions: [ObjectIdentifier: VoiceSession] = [:]

    init(client: APIClient, instance: String, cid: String? = nil, inCar: Bool = false) {
        self.client = client
        self.instance = instance
        self.cid = cid
        self.inCar = inCar
        language = VoicePreferences.language(for: instance)
    }

    /// The voice mode already open for this chat, to show rather than start a second one beside it.
    static func open(instance: String, cid: String?) -> VoiceScreenModel? {
        guard let model = current, !model.closed, model.instance == instance, model.cid == cid else { return nil }
        return model
    }

    /// The voice mode open for any chat (CarPlay shows it, or ends it before starting another).
    static var openModel: VoiceScreenModel? {
        guard let model = current, !model.closed else { return nil }
        return model
    }

    /// The language toggle is off while a session is being set up (two would hold the audio at once).
    var canSwitchLanguage: Bool {
        switch phase {
        case .checking, .starting, .downloading: false
        case .choosingVoice, .running, .problem: true
        }
    }

    /// Once, as the screen first shows.
    func begin() {
        guard !began else { return }
        began = true
        openedAt = ProcessInfo.processInfo.systemUptime
        // The server timestamps replies to the second.
        startedAt = Date(timeIntervalSince1970: Date().timeIntervalSince1970.rounded(.down))
        UXLog.shared.record(.voice, "open", surface: logSurface)
        // Registered now so the car finds it while it starts; a model that then starts talking takes the place of any
        // other (start), and a second one never displaces the one that holds the audio.
        if Self.openModel?.session == nil { Self.current = self }
        ReadAloudRequests.shared.beginVoice(self)
        Task { await open() }
    }

    /// Ask for a voice when the server has no assignment for the language. A failed lookup starts the session with
    /// the last saved assignment if available.
    func open() async {
        guard !closed else { return }
        generation += 1
        let mine = generation
        phase = .checking
        // Talking takes the composer's place and the microphone from dictating, from the choice of a voice on.
        await FieldDictation.stopAny()
        guard mine == generation, !closed else { return }
        if !inCar, !VoiceChoiceMemory.systemVoiceAccepted(instance: instance, language: language),
           let voices = await client.voices(instance, within: .seconds(3)) {
            guard mine == generation, !closed else { return }
            if (voices.voices[language.rawValue] ?? nil) == nil {
                phase = .choosingVoice
                return
            }
        }
        guard mine == generation, !closed else { return }
        await start(mine)
    }

    /// The picker saved a voice: start with it.
    func voiceChosen(_ answer: VoicesResponse) async {
        guard phase == .choosingVoice, (answer.voices[language.rawValue] ?? nil) != nil, !closed else { return }
        generation += 1
        await start(generation)
    }

    /// "Use the system voice": remembered on this device for this instance and language, so it is not asked again.
    func useSystemVoice() async {
        guard phase == .choosingVoice, !closed else { return }
        VoiceChoiceMemory.acceptSystemVoice(instance: instance, language: language)
        generation += 1
        await start(generation)
    }

    /// CarPlay found it waiting on the voice picker: start with the system voice this time, without remembering that
    /// as the choice (the session says which voice stands in).
    /// Nothing is prompted on the iPhone while it is in the car.
    func startWithSystemVoice() async {
        guard phase == .choosingVoice, !closed else { return }
        generation += 1
        await start(generation, mayPrompt: false)
    }

    /// The problem's Download: the speech model, then the session. Only from that problem, for its language: a Download
    /// tapped on a stale alert (the car's, the iPhone's) after something else moved on does nothing.
    func download(_ model: VoiceLanguage) async {
        guard !closed, case .problem(let problem) = phase, problem.fix == .downloadModel(model) else { return }
        generation += 1
        let mine = generation
        phase = .downloading(model)
        do {
            try await VoiceSetup.downloadModel(model)
        } catch {
            guard mine == generation, !closed else { return }
            phase = .problem(VoiceStartProblem(message: Self.describe(error), fix: .downloadModel(model)))
            return
        }
        guard mine == generation, !closed else { return }
        await start(mine)
    }

    /// EN/IT: the session ends and one starts in the other language, which is remembered for the instance.
    func switchLanguage(to new: VoiceLanguage) async {
        guard new != language, canSwitchLanguage, !closed else { return }
        VoicePreferences.setLanguage(new, for: instance)
        language = new
        generation += 1
        await stopSession(sending: false)            // half a sentence, perhaps heard in the wrong language
        await open()
    }

    func setMuted(_ on: Bool) async {
        guard let session, session.muted != on else { return }
        UXLog.shared.record(.voice, "mute", surface: logSurface, ["on": .flag(on)])
        await session.setMuted(on)
    }

    /// Send what you said now (Send, in the car or on the screen).
    func submit() {
        session?.submit()
    }

    /// Add to the reply under way (Add, in the car or on the screen).
    func add() {
        session?.add()
    }

    /// Send on a pause, or only on Send: saved for this device, and the running session follows at once.
    func setAutoSend(_ on: Bool) {
        guard on != autoSend else { return }
        autoSend = on
        VoicePreferences.setAutoSend(on)
        session?.setAutoSend(on)
    }

    /// The voice settings form changed it: the open conversation follows.
    static func autoSendChanged(_ on: Bool) {
        openModel?.adoptAutoSend(on)
    }

    private func adoptAutoSend(_ on: Bool) {
        guard on != autoSend else { return }
        autoSend = on
        session?.setAutoSend(on)
    }

    /// The voice settings form changed the silence limit: the open conversation follows.
    static func idleLimitChanged(_ limit: TimeInterval) {
        openModel?.adoptIdleLimit(limit)
    }

    private func adoptIdleLimit(_ limit: TimeInterval) {
        guard limit != idleS else { return }
        idleS = limit
        session?.setIdleLimit(limit)
    }

    /// End, the screen closing, the chat changing, the instance's goodbye: the session ends for good. Your last words are
    /// sent, and the reply comes in the chat.
    func close(surface: UXSurface? = nil) async {
        guard !closed else { return }
        closed = true
        if let openedAt {
            let ms = Int((ProcessInfo.processInfo.systemUptime - openedAt) * 1000)
            UXLog.shared.record(.voice, "end", ms: ms, surface: surface ?? logSurface)
        }
        generation += 1
        await stopSession()
        if Self.current === self { Self.current = nil }
        ReadAloudRequests.shared.endVoice(self)
    }

    private func start(_ mine: Int, mayPrompt: Bool? = nil) async {
        let audioUse = IOSAudioUse.shared
        // A voice just previewed or a message just read lets the audio go in a moment.
        for _ in 0..<20 where audioUse.owner == .readAloud { try? await Task.sleep(for: .milliseconds(100)) }
        guard mine == generation, !closed else { return }
        guard audioUse.claim(.voice) else {
            let message = switch audioUse.owner {
            case .meeting: IOSAudioUse.meetingInProgress
            case .readAloud: "Read-aloud is still stopping. Try voice mode again in a moment."
            case .dictation: "Dictation is using the microphone. Stop it before starting voice mode."
            default: "Voice mode is already in use."
            }
            phase = .problem(VoiceStartProblem(message: message, fix: nil))
            return
        }
        var transferred = false
        defer { if !transferred { audioUse.release(.voice) } }
        phase = .starting
        let made: VoiceSession
        do {
            made = try await VoiceSetup.makeSession(client: client, instance: instance, cid: cid, language: language,
                                                    mayPrompt: mayPrompt ?? !inCar)
        } catch {
            guard mine == generation, !closed else { return }
            phase = .problem(Self.problem(error))
            return
        }
        made.takeAudioClaim(audioUse)
        transferred = true
        guard mine == generation, !closed else {
            await made.end()                         // made, never started: whatever it holds lets go
            return
        }
        made.draftOwner = draftOwner
        made.photoRequestChat = photoRequestChat
        #if os(iOS)
        if let delegate = AppDelegate.shared, let store = delegate.model.session?.store, store.client === client {
            made.messageLocation = store.outbox.messageLocation
            made.photoOriginals = delegate.photoOriginals
        }
        #endif
        made.shownInCar = inCar || shownInCar
        made.onReplyEnd = { [weak self] in self?.onReplyEnd?() }
        do {
            try await made.start()
        } catch {
            await made.end()                         // what did start (the audio graph) stops again
            guard mine == generation, !closed else { return }
            phase = .problem(Self.problem(error))
            return
        }
        guard mine == generation, !closed else {
            await made.end()
            return
        }
        session = made
        photoRequestChat?.talking = true
        made.shownInCar = inCar || shownInCar
        made.onHangUp = { [weak self] in Task { await self?.close() } }
        made.setAutoSend(autoSend)                   // switched (in the car) while it started: the session follows
        made.setIdleLimit(idleS)                     // settings may have changed while it started
        Self.current = self                          // it holds the audio: it is the conversation open now
        VoiceDebug.current = made
        phase = .running
        trackVoiceState(made, previous: .idle)
    }

    private func trackVoiceState(_ made: VoiceSession, previous: VoiceState) {
        guard session === made else { return }
        let state = made.state
        withObservationTracking {
            _ = made.state
        } onChange: { [weak self, weak made] in
            Task { @MainActor in
                if let made { self?.trackVoiceState(made, previous: state) }
            }
        }
        if state == .speaking, previous != .speaking {
            UXLog.shared.record(.voice, "speak", surface: logSurface)
        } else if state == .userTalking, previous == .speaking || previous == .thinking {
            UXLog.shared.record(.voice, "interrupt", surface: logSurface)
        }
    }

    private func stopSession(sending: Bool = true) async {
        if let stopping { await stopping.value; return }
        guard let ending = session else { return }
        session = nil
        photoRequestChat?.talking = false
        let key = ObjectIdentifier(ending)
        Self.pendingSessions[key] = ending
        if VoiceDebug.current === ending { VoiceDebug.current = nil }
        #if os(iOS)
        // Without its audio a locked iPhone would suspend the app before your last words are sent.
        let background = BackgroundTask(name: "End voice mode")
        #endif
        let task = Task {
            await ending.end(sending: sending)
        }
        stopping = task
        await task.value
        stopping = nil
        Task {
            await ending.waitForPendingSends()
            Self.pendingSessions[key] = nil
            #if os(iOS)
            await ending.waitUntilClosed()
            background.end()
            #endif
        }
    }

    static var hasWorkForQuit: Bool { current != nil || !pendingSessions.isEmpty }

    static func closeForQuit(within limit: Duration = .seconds(10)) async {
        await VoiceSession.waitForQuit(timeout: limit, closing: {
            if let model = current {
                if model.closed { await model.stopping?.value } else { await model.close() }
            }
            for (key, session) in pendingSessions {
                await session.waitForPendingSends()
                pendingSessions[key] = nil
            }
        }, onTimeout: keepForQuit)
    }

    /// No time left: what was said and not sent is kept for the next launch.
    static func keepForQuit() {
        let active = current?.session
        active?.preservePendingSendsForQuit()
        for session in pendingSessions.values where session !== active {
            session.preservePendingSendsForQuit()
        }
        current = nil
        pendingSessions.removeAll()
    }

    /// What a start failure says, with its fix where one is known: `VoiceSetup`'s own problems as they are, a missing
    /// speech model with Download.
    static func problem(_ error: any Error) -> VoiceStartProblem {
        if let problem = error as? VoiceStartProblem { return problem }
        if case .transcriberModelMissing(let model)? = error as? VoiceAudioError {
            return VoiceStartProblem(message: describe(error), fix: .downloadModel(model))
        }
        return VoiceStartProblem(message: describe(error), fix: nil)
    }

    private static func describe(_ error: any Error) -> String {
        (error as? LocalizedError)?.errorDescription ?? error.localizedDescription
    }
}

/// "Use the system voice", remembered per device, instance and language: the choose-a-voice step is asked once.
enum VoiceChoiceMemory {
    private static func key(_ instance: String, _ language: VoiceLanguage) -> String {
        "voice.systemVoice.\(instance).\(language.rawValue)"
    }

    static func systemVoiceAccepted(instance: String, language: VoiceLanguage) -> Bool {
        UserDefaults.standard.bool(forKey: key(instance, language))
    }

    static func acceptSystemVoice(instance: String, language: VoiceLanguage) {
        UserDefaults.standard.set(true, forKey: key(instance, language))
    }
}

/// The voice screen: on an iPhone or iPad a full-screen cover over the chat, on the Mac a panel where the composer
/// was, with the feed above it still updating. It shows the state, your words, the sentence being spoken, the status
/// and substitution lines, the last delay, and Mute, End, EN/IT and the voice settings. Closing it ends the session.
struct VoiceScreen: View {
    enum Style {
        case fullScreen
        case panel
    }

    let style: Style
    let chat: ChatStore
    /// Closes the screen (End, Cancel on the voice choice): the presenter's own flag.
    var close: () -> Void
    @State private var model: VoiceScreenModel
    @Environment(InstancesStore.self) private var draftOwner
    @Environment(\.scenePhase) private var scenePhase

    init(client: APIClient, chat: ChatStore, style: Style, close: @escaping () -> Void) {
        let instance = chat.instance
        let cid = chat.ref.seenID
        self.chat = chat
        self.style = style
        self.close = close
        _model = State(initialValue: VoiceScreenModel.open(instance: instance, cid: cid)
            ?? VoiceScreenModel(client: client, instance: instance, cid: cid))
    }

    var body: some View {
        Group {
            switch style {
            case .fullScreen: VoiceFullScreen(model: model, chat: chat, end: end)
            case .panel: VoicePanel(model: model, end: end)
            }
        }
        .uxScreen("voice")
        .onAppear {
            model.draftOwner = draftOwner
            model.followPhotoRequests(in: chat)
            model.begin()
        }
        .onChange(of: model.questionsBeingAnswered.isEmpty) { _, none in model.session?.cardSending(!none) }
        .onChange(of: model.settledQuestions) { old, new in model.questionsSettled(from: old, to: new) }
        // Ended elsewhere (End in CarPlay): the screen goes too.
        .onChange(of: model.closed) { _, closed in if closed { close() } }
        // The screen gone (closed, the chat changed, an earlier chat opened over it): the session ends, unless CarPlay
        // shows it too (there End or the car leaving ends it). The app going to the background or the iPhone locking
        // removes no view, so it does not end there.
        .onDisappear {
            if !model.shownInCar { Task { await model.close() } }
            close()
        }
        // Back from the system Settings with the permission given: try again without a tap.
        .onChange(of: scenePhase) { _, phase in
            if phase == .active, case .problem(let problem) = model.phase, case .openSettings = problem.fix {
                Task { await model.open() }
            }
        }
    }

    private func end() {
        Task { await model.close() }
        close()
    }
}

/// A question waiting for a tap, over the conversation that goes on: the chat's own card, whole. Two plain choices, as an
/// approval has, are two buttons, with Other… for the rest of the card; any other question is answered as in the chat.
private struct VoiceQuestionCard: View {
    let question: SentItem
    let chat: ChatStore
    var dismiss: () -> Void
    @State private var whole = false

    private var twoChoices: [String]? {
        guard !whole, let choices = question.choices, !choices.multiple, choices.options.count == 2,
              choices.options.allSatisfy({ $0.detail == nil }),
              let file = question.file, chat.questionAnswers.pending[file] == nil else { return nil }
        return choices.options.map(\.label)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s12) {
            MessageMarkdown(source: question.text)
            if let labels = twoChoices {
                FlowLayout(spacing: Design.Space.s12) {
                    Button { answer(0) } label: { Text(verbatim: labels[0]) }
                        .buttonStyle(.borderedProminent)
                        .foregroundStyle(Color.onAccent)
                    Button { answer(1) } label: { Text(verbatim: labels[1]) }
                        .buttonStyle(.bordered)
                    Button("Other…") { whole = true }
                        .buttonStyle(.bordered)
                }
            } else if let choices = question.choices {
                QuestionCard(message: question, choices: choices)
            }
            Button(action: dismiss) { Text("Not now", tableName: "PDFMarks") }
                .buttonStyle(.plain)
                .font(.callout)
                .foregroundStyle(Color.textSecondary)
                .frame(minHeight: 44)
        }
        .padding(Design.Space.s12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color.brand.opacity(0.06), in: RoundedRectangle(cornerRadius: Design.Radius.card, style: .continuous))
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("voice-question")
    }

    /// A second tap does nothing: the first one's request is kept, and the server takes one answer.
    private func answer(_ choice: Int) {
        guard let file = question.file else { return }
        Task { await chat.answerQuestion(file: file, picked: [choice], other: nil) }
    }
}

/// The iPhone's and iPad's voice screen: the instance, EN/IT and the settings at the top; the state large in the
/// middle with the words under it; Mute and End at the thumb.
private struct VoiceFullScreen: View {
    let model: VoiceScreenModel
    let chat: ChatStore
    var end: () -> Void
    @State private var showingTuning = false
    #if os(iOS)
    @Environment(\.scenePhase) private var scenePhase
    @State private var visible = false
    @State private var cameraSession: VoiceSession?
    @State private var cameraRequest: TalkPhotoRequest?
    @State private var cameraCapturing = false
    @State private var openedRequests: Set<String> = []
    @State private var cameraDenied = false
    @State private var photoError = false
    #endif

    var body: some View {
        VStack(spacing: 0) {
            topBar
            Group {
                switch model.phase {
                case .choosingVoice:
                    VoiceChooseStep(model: model, cancel: nil)
                        .padding(.horizontal, Design.Space.gutter)
                case .running:
                    if let session = model.session {
                        let question = model.questions.first
                        ScrollView {
                            VStack(spacing: Design.Space.s24) {
                                VoiceStateHeading(state: session.state, muted: session.muted, instance: model.instance,
                                                  size: question == nil ? .large : .compact)
                                if let question {
                                    VoiceQuestionCard(question: question, chat: chat,
                                                      dismiss: { model.dismissQuestion(question) })
                                        .id(question.key)
                                }
                                VoiceLines(session: session, instance: model.instance, size: .large)
                                VoiceDelay(latency: session.latency)
                                #if os(iOS)
                                if let request = model.photoRequests.first {
                                    requestedPhoto(request, in: session)
                                }
                                if !session.pendingPhotos.isEmpty { pendingPhotos(session) }
                                #endif
                            }
                            .padding(.horizontal, Design.Space.gutter)
                            .padding(.vertical, Design.Space.s24)
                            .frame(maxWidth: Design.measure)
                            .frame(maxWidth: .infinity)
                        }
                        .scrollBounceBehavior(.basedOnSize)
                    }
                default:
                    ScrollView {
                        VoiceSetupState(model: model, compact: false)
                            .padding(.horizontal, Design.Space.gutter)
                            .padding(.vertical, Design.Space.s24)
                            .frame(maxWidth: Design.measure)
                            .frame(maxWidth: .infinity)
                    }
                    .scrollBounceBehavior(.basedOnSize)
                }
            }
            .frame(maxHeight: .infinity)
            #if os(iOS)
            VoiceBottomBar(model: model, end: end, takePhoto: cameraAvailable ? { takePhoto() } : nil)
            #else
            VoiceBottomBar(model: model, end: end)
            #endif
        }
        .background(Color.canvas.ignoresSafeArea())
        #if os(iOS)
        .accessibilityHidden(cameraSession != nil)
        .overlay {
            if let session = cameraSession {
                VoiceCameraView(instruction: activeCameraInstruction, onShutter: {
                                    cameraCapturing = true
                                    session.takingPhoto = true
                                },
                                onCapture: { image, original in
                                    guard cameraSession === session else { return }
                                    attachPhoto(image, original: original, to: session, request: cameraRequest)
                                    closeCamera()
                                },
                                onFailure: {
                                    cameraCapturing = false
                                    session.takingPhoto = false
                                    reconcileCamera()
                                },
                                onClose: closeCamera)
                    .id(cameraRequest?.file)        // a newer request starts the camera again
            }
        }
        .onChange(of: model.session.map(ObjectIdentifier.init)) { _, _ in closeCamera() }
        .onChange(of: model.photoRequests, initial: true) { reconcileCamera() }
        .onChange(of: automaticRequest) { reconcileCamera() }
        .onAppear { visible = true }
        .onDisappear {
            visible = false
            closeCamera()
        }
        .cameraPermissionAlert(denied: $cameraDenied)
        .alert("Could not attach the photo", isPresented: $photoError) {
            Button("OK", role: .cancel) {}
        }
        #endif
    }

    #if os(iOS)
    private var activeCameraInstruction: String? {
        guard let request = cameraRequest, model.photoRequests.contains(request) else { return nil }
        return request.instruction
    }

    private var automaticRequest: TalkPhotoRequest? {
        guard visible, !showingTuning, !cameraDenied, !photoError, !model.closed, scenePhase == .active,
              !model.shownInCar, model.session?.shownInCar == false,
              CameraAccess.isAvailable, CameraAccess.isAuthorized,
              model.session?.canAnswerPhotoRequest == true, cameraSession == nil,
              let request = model.photoRequests.first, !openedRequests.contains(request.file) else { return nil }
        return request
    }

    private func reconcileCamera() {
        if let request = cameraRequest, !cameraCapturing, !model.photoRequests.contains(request) {
            closeCamera()
        }
        if let request = automaticRequest, let session = model.session {
            openCamera(for: session, request: request)
        }
    }

    private func requestedPhoto(_ request: TalkPhotoRequest, in session: VoiceSession) -> some View {
        VStack(spacing: Design.Space.s8) {
            Text(verbatim: request.instruction).font(.headline)
            FlowLayout(spacing: Design.Space.s12) {
                Button { takePhoto(request: request) } label: {
                    Text("Take photo", tableName: "PhotoRequest")
                }
                .buttonStyle(CompactAccentButton())
                .disabled(!cameraAvailable || !session.canAnswerPhotoRequest)
                Button { model.dismissPhotoRequest(request) } label: {
                    Text("Not now", tableName: "PDFMarks")
                }
                .buttonStyle(.plain)
            }
        }
    }

    private func openCamera(for session: VoiceSession, request: TalkPhotoRequest?) {
        PhotoCodes.warmUp()
        if let request { openedRequests.insert(request.file) }
        cameraRequest = request
        cameraSession = session
    }

    private var debugPhoto: String? {
        #if DEBUG
        if let path = ProcessInfo.processInfo.environment["SHAFT_DEV_VOICE_PHOTO"], !path.isEmpty { return path }
        #endif
        return nil
    }

    private var cameraAvailable: Bool { debugPhoto != nil || CameraAccess.isAvailable }

    private func takePhoto(request: TalkPhotoRequest? = nil) {
        guard let session = model.session, session.canAttachPhoto, cameraSession == nil,
              request == nil || session.canAnswerPhotoRequest else { return }
        if let path = debugPhoto {
            let url = path.hasPrefix("/") ? URL(fileURLWithPath: path) : URL.documentsDirectory.appending(path: path)
            if let original = try? Data(contentsOf: url), let image = UIImage(data: original) {
                attachPhoto(image, original: original, to: session, request: request)
            } else { photoError = true }
            return
        }
        Task {
            let allowed = await CameraAccess.request()
            guard visible, model.session === session, !model.closed, cameraSession == nil,
                  request.map({ model.photoRequests.contains($0) }) ?? true else { return }
            if allowed {
                openCamera(for: session, request: request)
            } else {
                cameraDenied = true
            }
        }
    }

    private func attachPhoto(_ image: UIImage, original: Data, to session: VoiceSession,
                             request: TalkPhotoRequest?) {
        guard let (data, name) = ItemImport.cameraPhoto(Self.lighter(image)) else {
            photoError = true
            return
        }
        let encode: @Sendable () async -> Data? = { SharedImage.cameraJPEG(original) }
        if let request {
            photoError = !session.answerPhotoRequest(request.file, data: data, name: name, shot: original,
                                                     original: encode)
        } else {
            photoError = !session.attachPhoto(data: data, name: name, shot: original, original: encode)
        }
    }

    /// Small enough to go with your words without holding them back on a slow connection (a full photo is several
    /// megabytes), large enough to read a page in it.
    private static func lighter(_ image: UIImage) -> UIImage {
        let longest = max(image.size.width, image.size.height) * image.scale, limit: CGFloat = 2048
        guard longest > limit else { return image }
        let size = CGSize(width: image.size.width * image.scale * limit / longest,
                          height: image.size.height * image.scale * limit / longest)
        return image.preparingThumbnail(of: size) ?? image
    }

    private func closeCamera() {
        cameraSession?.takingPhoto = false
        cameraSession = nil
        cameraRequest = nil
        cameraCapturing = false
    }

    private func pendingPhotos(_ session: VoiceSession) -> some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            Text("Goes with what you say next")
                .font(.footnote)
                .foregroundStyle(Color.textSecondary)
            ScrollView(.horizontal) {
                HStack {
                    ForEach(session.pendingPhotos, id: \.fileURL) { file in
                        ZStack(alignment: .topTrailing) {
                            if let image = UIImage(contentsOfFile: file.fileURL.path) {
                                Image(uiImage: image)
                                    .resizable()
                                    .scaledToFill()
                                    .frame(width: 76, height: 76)
                                    .clipped()
                                    .accessibilityHidden(true)
                            }
                            Button { session.removePhoto(file) } label: {
                                Image(systemName: "xmark.circle.fill")
                                    .foregroundStyle(.white, .black)
                                    .font(.title2)
                                    .padding(4)
                            }
                            .accessibilityLabel("Remove photo")
                        }
                    }
                }
            }
        }
    }
    #endif

    private var topBar: some View {
        HStack(spacing: Design.Space.s12) {
            Text(model.instance)
                .font(.headline)
                .foregroundStyle(Color.textPrimary)
                .lineLimit(1)
                .accessibilityAddTraits(.isHeader)
            Spacer(minLength: Design.Space.s8)
            VoiceLanguageToggle(model: model)
            VoiceTuningButton(showing: $showingTuning)
        }
        .padding(.horizontal, Design.Space.gutter)
        .padding(.vertical, Design.Space.s8)
    }
}

/// The Mac's voice panel, where the composer was: one glass block with the state and its controls in a row, the words
/// under them. The feed stays above it.
private struct VoicePanel: View {
    let model: VoiceScreenModel
    var end: () -> Void
    @State private var showingTuning = false
    #if os(macOS)
    @State private var choosingPhoto = false
    @State private var pickedPhoto: PhotosPickerItem?
    @State private var choosingFor: TalkPhotoRequest?
    #endif

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s12) {
            ViewThatFits(in: .horizontal) {
                HStack(spacing: Design.Space.s12) {
                    heading
                    Spacer(minLength: Design.Space.s8)
                    controls
                }
                VStack(alignment: .leading, spacing: Design.Space.s8) {
                    heading
                    HStack(spacing: Design.Space.s12) {
                        Spacer(minLength: 0)
                        controls
                    }
                }
            }
            switch model.phase {
            case .running:
                if let session = model.session {
                    VoiceLines(session: session, instance: model.instance, size: .compact)
                    #if os(macOS)
                    if let request = model.photoRequests.first {
                        Text(verbatim: request.instruction).font(.headline)
                        FlowLayout(spacing: Design.Space.s12) {
                            Button {
                                PhotoCodes.warmUp()
                                choosingFor = request
                                choosingPhoto = true
                            } label: { Text("Choose a photo", tableName: "PhotoRequest") }
                            .buttonStyle(CompactAccentButton())
                            .disabled(!session.canAnswerPhotoRequest)
                            Button { model.dismissPhotoRequest(request) } label: {
                                Text("Not now", tableName: "PDFMarks")
                            }
                            .buttonStyle(.plain)
                        }
                    }
                    #endif
                }
            case .choosingVoice:
                Text("Choose a voice for \(model.instance) to start.")
                    .font(.footnote)
                    .foregroundStyle(Color.textSecondary)
            default:
                VoiceSetupState(model: model, compact: true)
            }
        }
        .padding(Design.Space.s12)
        .background {
            Color.clear.glassSurface(in: RoundedRectangle(cornerRadius: Design.Radius.composer, style: .continuous))
        }
        .frame(maxWidth: Design.measure)
        .padding(.horizontal, Design.Space.gutter)
        .padding(.vertical, Design.Space.s8)
        .frame(maxWidth: .infinity)
        #if os(macOS)
        .photosPicker(isPresented: $choosingPhoto, selection: $pickedPhoto, matching: .images)
        .onChange(of: pickedPhoto) { _, item in
            guard let item, let request = choosingFor, let session = model.session else { return }
            pickedPhoto = nil
            Task {
                await session.holdingTurn {
                    model.sendChosenPhoto(await ItemImport.photo(item), for: request, in: session)
                }
            }
        }
        #endif
        .sheet(isPresented: Binding(get: { model.phase == .choosingVoice },
                                    set: { shown in if !shown, model.phase == .choosingVoice { end() } })) {
            VoiceChooseStep(model: model, cancel: end)
                .padding(.horizontal, Design.Space.gutter)
                .padding(.top, Design.Space.s16)
                .background(Color.canvas)
                .sheetFrame(minWidth: 480, minHeight: 520)
        }
    }

    private var heading: some View {
        HStack(spacing: Design.Space.s12) {
            VoiceStateHeading(state: model.session?.state ?? .idle, muted: model.session?.muted ?? false,
                              instance: model.instance, size: .compact, title: setupTitle)
            if let session = model.session {
                VoiceDelay(latency: session.latency)
            }
        }
    }

    /// The heading's words before the session runs (the indicator rests then).
    private var setupTitle: String? {
        switch model.phase {
        case .checking, .starting, .running: nil
        case .choosingVoice: String(localized: "Choose a voice")
        case .downloading: String(localized: "Downloading")
        case .problem: String(localized: "Not started")
        }
    }

    private var controls: some View {
        HStack(spacing: Design.Space.s8) {
            VoiceLanguageToggle(model: model)
            VoiceTuningButton(showing: $showingTuning)
            if model.phase == .running, let session = model.session {
                VoiceSendButton(model: model, session: session, compact: true)
                VoiceAddButton(model: model, session: session, compact: true)
                VoiceMuteButton(model: model, session: session, compact: true)
            }
            VoiceEndButton(compact: true, end: end)
                .keyboardShortcut(.cancelAction)
        }
    }
}
