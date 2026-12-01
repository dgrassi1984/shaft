import Foundation
import Observation
import SHAFTKit

/// Dictation into the composer (its 🎙 button): the microphone into the on-device transcriber, as voice mode hears,
/// with what is heard written into the draft live, after what was already there (`DictationText`). Nothing is sent:
/// you read it, fix it and send it as you would a typed message. The language is the one voice mode uses with the
/// instance (VoicePreferences), switched from the button's menu.
///
/// Dictation stops, keeping the text as it stands, on a second tap, on Send, when you type or paste into the field
/// (the draft changed under it), when the chat changes or the composer goes away, and when the app goes to the
/// background. A refused permission or a missing speech model is a `problem`, with its fix (Open Settings, Download).
@MainActor @Observable
final class ComposerDictation {
    enum Phase: Equatable {
        case idle
        /// Permissions, the speech model and the microphone are being readied.
        case starting
        case listening
        /// The language's speech model is downloading (the problem's Download), then dictation starts.
        case downloading(VoiceLanguage)
    }

    private(set) var phase: Phase = .idle
    /// Why dictation could not start, for the composer's alert.
    var problem: VoiceStartProblem?

    var isActive: Bool { phase != .idle }

    #if DEBUG
    /// The composer's dictation on screen, for the Mac's scripted driver (`dictation`, `dictationwait`).
    static weak var shown: ComposerDictation?
    #endif

    @ObservationIgnored private var source: (any TranscriptSource)?
    @ObservationIgnored private var graph: VoiceAudioGraph?
    /// This run holds `IOSAudioUse` (the microphone and, on iOS, the audio session) as `.dictation`.
    @ObservationIgnored private var claimed = false
    @ObservationIgnored private weak var chat: ChatStore?
    @ObservationIgnored private var text = DictationText(base: "")
    /// What dictation last wrote into the draft: a draft that no longer reads so was changed by hand.
    @ObservationIgnored private var written: String?
    /// Bumped by every start and stop, so a late result or a start that finished after a stop does nothing.
    @ObservationIgnored private var generation = 0

    /// Start dictating into `chat`'s draft in `language`, or stop when already dictating.
    func toggle(chat: ChatStore, language: VoiceLanguage) async {
        if isActive {
            await stop()
        } else {
            await start(chat: chat, language: language)
        }
    }

    /// Every start, stop and download takes its turn (`generation`) before its first wait, and gives up after any wait
    /// once a later one has taken it: a stop, a send or the chat closing always wins over a start still on its way.
    func start(chat: ChatStore, language: VoiceLanguage) async {
        generation += 1
        let mine = generation
        problem = nil
        phase = .starting
        await release()                                  // a run before this one (a language switch)
        guard mine == generation else { return }
        let audioUse = IOSAudioUse.shared
        guard audioUse.claim(.dictation) else {
            phase = .idle
            problem = VoiceStartProblem(message: Self.busy(audioUse.owner), fix: nil)
            return
        }
        claimed = true
        let made: (any TranscriptSource, VoiceAudioGraph)
        do {
            made = try await VoiceSetup.makeDictation(language: language)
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
        self.chat = chat
        text = DictationText(base: chat.draft.text)
        written = chat.draft.text
        do {
            try await source.start(language: language) { [weak self] event in
                Task { @MainActor in self?.heard(event, generation: mine) }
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
    }

    /// Stop now, keeping the draft as it stands (the volatile words included). Safe when not dictating.
    func stop() async {
        generation += 1
        phase = .idle
        await release()
    }

    /// The problem's Download: the speech model, then dictation into `chat`.
    func download(_ language: VoiceLanguage, chat: ChatStore) async {
        generation += 1
        let mine = generation
        problem = nil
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
        await start(chat: chat, language: language)
    }

    /// The draft changed: by dictation (nothing to do), or by hand while dictating, which stops it.
    func draftChanged(to draft: String) {
        guard phase == .listening, let written, draft != written else { return }
        Task { await stop() }
    }

    private func heard(_ event: TranscriptEvent, generation mine: Int) {
        guard mine == generation, phase == .listening, let chat else { return }
        // Typed into while a result was on its way: the hand wins, and dictation stops.
        guard chat.draft.text == written else {
            Task { await stop() }
            return
        }
        text.apply(event)
        let new = text.text
        guard new != chat.draft.text else { return }
        written = new
        chat.draft.text = new
    }

    /// Let go of the run: what it holds is taken at once, so a release meanwhile never stops it twice, and the audio
    /// claim goes back only once the microphone and the audio session are let go.
    private func release() async {
        let source = source
        let graph = graph
        let wasClaimed = claimed
        self.source = nil
        self.graph = nil
        claimed = false
        chat = nil
        written = nil
        await source?.stop()
        graph?.stop()
        if wasClaimed { IOSAudioUse.shared.release(.dictation) }
    }

    private static func busy(_ owner: IOSAudioUse.Owner?) -> String {
        switch owner {
        case .meeting: "Stop the meeting recording before dictating."
        case .voice: "Voice mode is using the microphone. End it before dictating."
        case .readAloud: "Read-aloud is still stopping. Try dictating again in a moment."
        case .dictation, nil: "Dictation is already running in another chat. Stop it there first."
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
