import Foundation
import Observation
import SHAFTKit
import SwiftUI

/// Dictation into a field (its 🎙, `DictateButton`): the composer's, a ↩ Reply card's answer, a comment, feedback. The
/// microphone goes into the on-device transcriber, as voice mode hears, with what is heard written into the field live,
/// after what was already there (`DictationText`). Nothing is sent: you read it, fix it and send it as you would typed
/// words. The language is the one voice mode uses with the instance (VoicePreferences), switched from the button's menu.
///
/// Each field has its own; one listens at a time, and starting in one field stops the other. Dictation stops, keeping
/// the text as it stands, on a second tap, on Send, and when you type or paste into the field (the text changed under
/// it). On iOS it also stops when the field goes away or the app goes to the background. On the Mac it goes on behind
/// another app's window, minimized or hidden, and a chat's (`of`) goes on while something else is on show: its text is
/// the chat's draft, and `DictationPill` shows that it listens. Elsewhere the text goes with the field, so dictation
/// stops with it. Closing the window stops it. A refused permission or a missing speech model is a `problem`, with its
/// fix (Open Settings, Download).
@MainActor @Observable
final class FieldDictation {
    enum Phase: Equatable {
        case idle
        /// Permissions, the speech model and the microphone are being readied.
        case starting
        case listening
        /// The language's speech model is downloading (the problem's Download), then dictation starts.
        case downloading(VoiceLanguage)
        /// Waiting for the server Mac to refine the dictated audio clip.
        case refining
    }

    private(set) var phase: Phase = .idle {
        didSet {
            isActive ? ScreenAwake.shared.hold(awakeReason) : ScreenAwake.shared.release(awakeReason)
            tell()
        }
    }
    /// Why dictation could not start, for the button's alert.
    var problem: VoiceStartProblem? { didSet { tell() } }

    var isActive: Bool { phase != .idle && phase != .refining }

    private func tell() {
        if isActive || phase == .refining || problem != nil {
            DictationUnderWay.shared.dictation = self
        } else if DictationUnderWay.shared.dictation === self {
            DictationUnderWay.shared.dictation = nil
        }
    }

    /// The chat whose draft it writes (`of`); nil for a field whose text is its view's own.
    @ObservationIgnored private(set) weak var chat: ChatStore?
    /// In that chat, the Reply card whose answer it writes; nil for the main field.
    @ObservationIgnored private var answer: Int?
    /// How many of its buttons are on show: a view made anew comes before the old one goes.
    private var buttons = 0
    /// Its field is on show.
    var onShow: Bool { buttons > 0 }

    /// Every chat's own, as long as its store lives: the chat shown again finds the dictation it left.
    private static let ofChats = NSMapTable<ChatStore, ChatDictations>.weakToStrongObjects()
    private final class ChatDictations { var fields: [Int?: FieldDictation] = [:] }

    /// The dictation of `chat`'s main field, or of its Reply card number `answer`.
    static func of(_ chat: ChatStore, answer: Int? = nil) -> FieldDictation {
        let held = ofChats.object(forKey: chat) ?? ChatDictations()
        ofChats.setObject(held, forKey: chat)
        if let made = held.fields[answer] { return made }
        let new = FieldDictation()
        new.chat = chat
        new.answer = answer
        held.fields[answer] = new
        return new
    }

    /// The dictation last started: the one that listens, if any does.
    private static weak var latest: FieldDictation?
    /// The last run still letting go of the microphone: the next start, in this field or another, waits for it.
    private static var releasing: Task<Void, Never>?

    #if DEBUG
    /// The composer's main field's, for the Mac's scripted driver.
    static weak var composer: FieldDictation?
    /// What the driver's `dictation` and `dictationwait` read: the one last started, else the main field's.
    static var shown: FieldDictation? { latest ?? composer }
    #endif

    /// This field's own reason, so one field's stop never lets the screen lock under another's start.
    @ObservationIgnored private lazy var awakeReason = "dictation \(ObjectIdentifier(self))"

    @ObservationIgnored private var source: (any TranscriptSource)?
    @ObservationIgnored private var graph: VoiceAudioGraph?
    @ObservationIgnored private var capture: DictationAudioCapture?
    @ObservationIgnored private var client: APIClient?
    @ObservationIgnored private var instance: String?
    @ObservationIgnored private var language: VoiceLanguage?
    /// This run holds `IOSAudioUse` (the microphone and, on iOS, the audio session) as `.dictation`.
    @ObservationIgnored private var claimed = false
    @ObservationIgnored private var field: Binding<String>?
    @ObservationIgnored private var text = DictationText(base: "")
    /// What dictation last wrote into the field: a text that no longer reads so was changed by hand.
    @ObservationIgnored private var written: String?
    /// In-flight server refinement: cancelled if the operator edits the dictated span, sends or starts again.
    @ObservationIgnored private var refineTask: Task<Void, Never>?
    /// Short audio-tail sleep kept while stopping with refinement so trailing syllables reach the capture.
    @ObservationIgnored private var releaseTail: Task<Void, Never>?
    @ObservationIgnored private var pendingField: Binding<String>?
    @ObservationIgnored private var pendingSpan: DictationSpan?
    @ObservationIgnored private var pendingAudioSeconds: TimeInterval = 0
    /// Bumped by every start and stop, so a late result or a start that finished after a stop does nothing.
    @ObservationIgnored private var generation = 0

    private static let refinementTimeoutFloor: Duration = .seconds(20)
    /// Keep feeding the audio tap briefly after a stop request so trailing syllables are not clipped.
    private static let stopTail: Duration = .milliseconds(300)

    /// Start dictating into `field` in `language`, or stop when already dictating.
    func toggle(_ field: Binding<String>, language: VoiceLanguage, client: APIClient? = nil,
                instance: String? = nil) async {
        if isActive {
            await stop(refine: phase == .listening)
        } else {
            await start(field, language: language, client: client, instance: instance)
        }
    }

    /// Every start, stop and download takes its turn (`generation`) before its first wait, and gives up after any wait
    /// once a later one has taken it: a stop, a send or the field closing always wins over a start still on its way.
    func start(_ field: Binding<String>, language: VoiceLanguage, client: APIClient? = nil,
               instance: String? = nil) async {
        generation += 1
        let mine = generation
        cancelRefinement()
        problem = nil
        phase = .starting
        if let other = Self.latest, other !== self { other.stopNow() }
        Self.latest = self
        await release()                                  // a run before this one (a language switch, another field)
        guard mine == generation else { return }
        let audioUse = IOSAudioUse.shared
        guard audioUse.claim(.dictation) else {
            phase = .idle
            problem = VoiceStartProblem(message: Self.busy(audioUse.owner), fix: nil)
            return
        }
        claimed = true
        let audioCapture = (client != nil && VoicePreferences.refineDictation()) ? DictationAudioCapture() : nil
        let made: (any TranscriptSource, VoiceAudioGraph)
        do {
            made = try await VoiceSetup.makeDictation(language: language, onAudio: audioCapture?.audioTap)
        } catch {
            guard mine == generation else { return }
            await release()
            phase = .idle
            problem = Self.problem(error)
            return
        }
        guard mine == generation else {
            made.1.stop()
            return
        }
        let (source, graph) = made
        self.source = source
        self.graph = graph
        self.capture = audioCapture
        self.client = client
        self.instance = instance
        self.language = language
        self.field = field
        text = DictationText(base: field.wrappedValue)
        written = field.wrappedValue
        do {
            let onResult: @Sendable (TranscriptEvent) -> Void = { [weak self] event in
                Task { @MainActor in self?.heard(event, generation: mine) }
            }
            if let recoverable = source as? any RecoverableTranscriptSource {
                try await recoverable.start(language: language, onFailure: { [weak self] _ in
                    Task { @MainActor in await self?.endedBySource(generation: mine) }
                }, onResult: onResult)
            } else {
                try await source.start(language: language, onResult: onResult)
            }
        } catch {
            // A stop that came meanwhile already let go of this run (MicTranscriber never opened the microphone).
            guard mine == generation else { return }
            await release()
            phase = .idle
            problem = Self.problem(error)
            return
        }
        guard mine == generation else {
            // Stopped while the microphone was opening and after that stop let go: close what opened.
            await source.stop()
            graph.stop()
            return
        }
        phase = .listening
        if let client, audioCapture != nil {
            Task { await client.warmTranscription() }
        }
    }

    /// Stop, keeping the text as it stands (the volatile words included). When `refine` is true and refinement is
    /// enabled, keeps capturing a short audio tail and sends the clip to the server Mac to refine the inserted span.
    /// Safe when not dictating.
    func stop(refine: Bool = false) async {
        if refine, beginRefinement() {
            await Self.releasing?.value
            return
        }
        stopNow()
        await release()
    }

    /// Stop dictating for Composer Send: when listening or already refining with refinement enabled, run or await
    /// server refinement within a budget based on the captured audio and `timeout` as its floor.
    /// Returns true if refinement finished (or was not needed), false if it was cancelled.
    func finishForSend(timeout floor: Duration) async -> Bool {
        if phase == .listening {
            if !beginRefinement() {
                stopNow()
                await release()
                return true
            }
        }
        guard phase == .refining, let task = refineTask else {
            if phase != .idle {
                stopNow()
                await release()
            }
            return true
        }
        let mine = generation
        let timeout = DictationRefinementBudget.timeout(floor: floor, audioSeconds: pendingAudioSeconds)
        let timer = Task { @MainActor [weak self] in
            do {
                try await Task.sleep(for: timeout)
            } catch {
                return
            }
            guard let self, self.generation == mine, self.phase == .refining else { return }
            self.stopNow()
        }
        await task.value
        timer.cancel()
        return generation == mine
    }

    private func beginRefinement() -> Bool {
        guard phase == .listening, VoicePreferences.refineDictation(),
              let client, let capture, let field, let language,
              field.wrappedValue == written else { return false }
        let span = text.span
        let instance = self.instance
        generation += 1
        let mine = generation
        cancelRefinement()
        letGo(tail: Self.stopTail)
        pendingField = field
        pendingSpan = span
        pendingAudioSeconds = capture.duration
        phase = .refining
        let releasing = Self.releasing
        refineTask = Task { [weak self] in
            await releasing?.value
            guard !Task.isCancelled, let self, self.generation == mine, self.phase == .refining else { return }
            let wav = await Task.detached(priority: .userInitiated) { capture.finish() }.value
            guard !Task.isCancelled, self.generation == mine, self.phase == .refining else { return }
            guard let wav else {
                self.finishRefining(generation: mine)
                return
            }
            self.pendingAudioSeconds = DictationRefinementBudget.audioSeconds(in: wav)
            let timeout = DictationRefinementBudget.timeout(floor: Self.refinementTimeoutFloor,
                                                             audioSeconds: self.pendingAudioSeconds)
            let refined = await Self.transcribeWithTimeout(client: client, clip: wav, language: language,
                                                           instance: instance, timeout: timeout)
            guard !Task.isCancelled, self.generation == mine, self.phase == .refining else { return }
            guard let refined, let target = self.pendingField, var tracked = self.pendingSpan else {
                self.finishRefining(generation: mine)
                return
            }
            let current = target.wrappedValue
            self.finishRefining(generation: mine)
            if let updated = tracked.apply(refined: refined, to: current), updated != current {
                target.wrappedValue = updated
            }
        }
        return true
    }

    /// Stop writing at once, for a send that reads the field next; the microphone is let go right after.
    func stopNow() {
        generation += 1
        cancelRefinement()
        if phase != .idle { phase = .idle }
        letGo()
    }

    /// Stop whichever field is being dictated into.
    static func stopAny() async {
        await latest?.stop()
    }

    /// The dictation currently active or refining in `chat`, if any (main field or a Reply card).
    static func active(in chat: ChatStore) -> FieldDictation? {
        if let current = DictationUnderWay.shared.dictation, current.chat === chat, current.phase != .idle {
            return current
        }
        if let fields = ofChats.object(forKey: chat)?.fields.values,
           let found = fields.first(where: { $0.phase != .idle }) {
            return found
        }
        return nil
    }

    /// True when `chat` has a listening or refining dictation and server refinement is enabled.
    static func hasPendingAudio(in chat: ChatStore) -> Bool {
        guard VoicePreferences.refineDictation(), let current = active(in: chat) else { return false }
        return current.phase == .listening || current.phase == .refining
    }

    /// Stop dictating into `chat` (main field or a Reply card) for Send, using `timeout` as the refinement budget floor.
    @discardableResult
    static func finishForSend(in chat: ChatStore, timeout: Duration) async -> Bool {
        var fields: [FieldDictation] = []
        if let listed = ofChats.object(forKey: chat)?.fields.values {
            for field in listed where field.phase != .idle { fields.append(field) }
        }
        if let latest, latest.chat === chat, latest.phase != .idle, !fields.contains(where: { $0 === latest }) {
            fields.append(latest)
        }
        var allCompleted = true
        for field in fields {
            if !(await field.finishForSend(timeout: timeout)) {
                allCompleted = false
            }
        }
        return allCompleted
    }

    /// Stop dictating into `chat`, its main field or a card's answer (its send takes them all).
    static func stop(in chat: ChatStore) async {
        if let fields = ofChats.object(forKey: chat)?.fields.values {
            for field in fields where field.phase != .idle { await field.stop() }
        }
        if let latest, latest.chat === chat { await latest.stop() }
    }

    /// Stop dictating into an answer of `chat`'s Reply cards, at once.
    static func stopAnswers(in chat: ChatStore) {
        if let fields = ofChats.object(forKey: chat)?.fields {
            for (answer, field) in fields where answer != nil && field.phase != .idle { field.stopNow() }
        }
        if let latest, latest.chat === chat, latest.answer != nil { latest.stopNow() }
    }

    /// Its button came on show.
    func shown() { buttons += 1 }

    /// Its button went: so does dictation, but for a chat's on the Mac.
    func gone() {
        buttons -= 1
        guard buttons <= 0 else { return }
        #if os(macOS)
        if chat != nil { return }
        #endif
        stopNow()
    }

    /// The problem's Download: the speech model, then dictation into `field`.
    func download(_ language: VoiceLanguage, into field: Binding<String>, client: APIClient? = nil,
                  instance: String? = nil) async {
        generation += 1
        let mine = generation
        cancelRefinement()
        problem = nil
        if let other = Self.latest, other !== self { other.stopNow() }
        Self.latest = self
        phase = .downloading(language)
        await release()
        guard mine == generation else { return }
        do {
            try await VoiceSetup.downloadModel(language)
        } catch {
            guard mine == generation else { return }
            phase = .idle
            problem = Self.problem(error)
            return
        }
        guard mine == generation else { return }
        await start(field, language: language, client: client, instance: instance)
    }

    /// The field's text changed: by dictation (nothing to do), or by hand while dictating (stops it) or while refining
    /// (tracks the span or drops the refinement if the dictated span itself was edited).
    func textChanged(to text: String) {
        if phase == .refining {
            pendingSpan?.trackEdit(to: text)
            if pendingSpan?.isIntact == false {
                generation += 1
                cancelRefinement()
                phase = .idle
            }
            return
        }
        guard phase == .listening, let written, text != written else { return }
        stopNow()
    }

    private func endedBySource(generation mine: Int) async {
        guard mine == generation, phase == .listening else { return }
        await stop(refine: true)
    }

    private func heard(_ event: TranscriptEvent, generation mine: Int) {
        guard mine == generation, phase == .listening, let field else { return }
        // Typed into while a result was on its way: the hand wins, and dictation stops.
        guard field.wrappedValue == written else { return stopNow() }
        text.apply(event)
        let new = text.text
        guard new != field.wrappedValue else { return }
        written = new
        field.wrappedValue = new
    }

    private func cancelRefinement() {
        releaseTail?.cancel()
        releaseTail = nil
        refineTask?.cancel()
        refineTask = nil
        pendingField = nil
        pendingSpan = nil
        pendingAudioSeconds = 0
    }

    private func finishRefining(generation mine: Int) {
        guard mine == generation else { return }
        releaseTail = nil
        refineTask = nil
        pendingField = nil
        pendingSpan = nil
        pendingAudioSeconds = 0
        if phase == .refining { phase = .idle }
    }

    private nonisolated static func transcribeWithTimeout(
        client: APIClient, clip: Data, language: VoiceLanguage, instance: String?, timeout: Duration
    ) async -> String? {
        await withTaskGroup(of: String?.self) { group in
            group.addTask {
                try? await client.transcribe(clip: clip, language: language, instance: instance)
            }
            group.addTask {
                try? await Task.sleep(for: timeout)
                return nil
            }
            let result = await group.next() ?? nil
            group.cancelAll()
            return result
        }
    }

    /// Let go of the run, and wait until it and any run before it, in any field, has let go of the microphone.
    private func release() async {
        letGo()
        await Self.releasing?.value
    }

    /// Let go of the run: what it holds is taken at once, so a release meanwhile never stops it twice, and the audio
    /// claim goes back only once the microphone and the audio session are let go. When `tail` is non-zero, the audio
    /// tap keeps feeding the capture briefly before stopping so trailing syllables reach the WAV.
    private func letGo(tail: Duration = .zero) {
        let source = source
        let graph = graph
        let wasClaimed = claimed
        self.source = nil
        self.graph = nil
        self.capture = nil
        self.client = nil
        self.instance = nil
        self.language = nil
        claimed = false
        field = nil
        written = nil
        guard source != nil || graph != nil || wasClaimed else { return }
        releaseTail?.cancel()
        let tailTask: Task<Void, Never>? = tail > .zero ? Task {
            try? await Task.sleep(for: tail)
        } : nil
        releaseTail = tailTask
        let before = Self.releasing
        Self.releasing = Task {
            await before?.value
            await tailTask?.value
            await source?.stop()
            graph?.stop()
            if wasClaimed { IOSAudioUse.shared.release(.dictation) }
        }
    }

    private static func busy(_ owner: IOSAudioUse.Owner?) -> String {
        switch owner {
        case .meeting: "Stop the meeting recording before dictating."
        case .voice: "Voice mode is using the microphone. End it before dictating."
        case .readAloud: "Read-aloud is still stopping. Try dictating again in a moment."
        #if os(macOS)
        case .cowork: "Co-work is still releasing the microphone."
        #endif
        case .dictation, nil: "Dictation is still stopping. Try again in a moment."
        }
    }

    private static func problem(_ error: Error) -> VoiceStartProblem {
        if let problem = error as? VoiceStartProblem { return problem }
        if case VoiceAudioError.transcriberModelMissing(let language) = error {
            return VoiceStartProblem(message: error.localizedDescription, fix: .downloadModel(language))
        }
        return VoiceStartProblem(message: "Dictation could not start: \(error.localizedDescription)", fix: nil)
    }
}

/// The dictation that runs, or that could not start: what `DictationPill` shows while its field is not on show.
@MainActor @Observable
final class DictationUnderWay {
    static let shared = DictationUnderWay()
    fileprivate(set) var dictation: FieldDictation?
}
