import AVFoundation
import Observation

/// Reads a reply aloud on the watch: the sentences the iPhone prepared (markup already turned into speech), in the
/// instance's voice. A voice of the server's (the one the Mac and the iPhone speak) arrives as one AAC clip per
/// sentence, inside the reply (mailbox) or just after it (iPhone, `WatchSpeechClip`); a sentence whose clip does not
/// come in time, or an Apple voice, is said by the watch's synthesizer: the instance's voice when the watch has it
/// installed, else the watch's voice for the reply's language.
@MainActor
@Observable
final class WatchSpeaker: NSObject {
    private(set) var speaking = false
    /// While a conversation is open, its sound: the reply plays through it, so that the microphone does not hear it.
    @ObservationIgnored var output: WatchVoiceAudio?
    @ObservationIgnored private let synthesizer = AVSpeechSynthesizer()
    @ObservationIgnored private var reading: Task<Void, Never>?
    /// What the current sentence waits on: the synthesizer's or the player's end, or a stall.
    @ObservationIgnored private var sentenceDone: CheckedContinuation<Void, Never>?
    @ObservationIgnored private var utterance: AVSpeechUtterance?
    @ObservationIgnored private var player: AVAudioPlayer?
    /// The clip playing failed to decode or ended unsuccessfully.
    @ObservationIgnored private var clipFailed = false
    @ObservationIgnored private var watchdog: Task<Void, Never>?
    /// Clips received for each reply (`instance` + `mid`), by sentence; only the latest few replies are kept.
    @ObservationIgnored private var clips: [String: [Int: Data]] = [:]
    @ObservationIgnored private var clipOrder: [String] = []
    /// No sign of speech (no start, no spoken word) for this long and the sentence is over, so ■ never stays on while
    /// nothing is heard (an audio queue that fails after the synthesizer said it started never finishes).
    private static let stallTimeout: Duration = .seconds(5)
    // No `setActive` here: it can block the main thread (the system logs it as a hang risk). The synthesizer and the
    // player switch the session on themselves, with the category set in `speak`, and nothing needs switching off: the
    // watch's speech ducks no other audio.

    override init() {
        super.init()
        synthesizer.delegate = self
    }

    private static func key(_ instance: String, _ mid: String?) -> String { "\(instance)\u{1F}\(mid ?? "")" }

    /// A sentence in the server voice, for the reply it names (which may not have arrived yet).
    func received(_ clip: WatchSpeechClip) {
        let key = Self.key(clip.instance, clip.mid)
        if clips[key] == nil {
            clipOrder.append(key)
            if clipOrder.count > 4 { clips[clipOrder.removeFirst()] = nil }
        }
        clips[key, default: [:]][clip.index] = clip.audio
    }

    /// `sentence` is called as each begins, `finished` when the reply was read to its end (not when it was stopped).
    func speak(_ reply: WatchReplyPayload, sentence said: ((String) -> Void)? = nil, finished: (() -> Void)? = nil) {
        stop()
        let sentences = (reply.spoken.isEmpty ? [reply.text] : reply.spoken)
            .filter { !$0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }
        guard !sentences.isEmpty else { finished?(); return }
        let voice = reply.voice.flatMap { AVSpeechSynthesisVoice(identifier: $0) }
            ?? AVSpeechSynthesisVoice(language: reply.language)
        // A conversation has set the session for its microphone.
        if output == nil { try? AVAudioSession.sharedInstance().setCategory(.playback, mode: .spokenAudio) }
        speaking = true
        let key = Self.key(reply.instance, reply.mid)
        // The clips follow the spoken sentences one to one; with no spoken sentences there are none.
        let clipped = reply.hasServerVoice && !reply.spoken.isEmpty
        let speed = reply.playbackSpeed
        reading = Task { [weak self] in
            var serverQuiet = false
            for (index, sentence) in sentences.enumerated() {
                guard let self, !Task.isCancelled else { return }
                var clip = clipped ? reply.speech.flatMap { index < $0.count ? $0[index] : nil } : nil
                if clipped, clip == nil, reply.speechFollows, !serverQuiet {
                    clip = await self.clip(key, index, within: WatchSpeechClip.wait(index: index))
                    // A clip that never came (the iPhone has had longer than it gives the server, so it is gone): the
                    // rest is not waited for either. A clip the server could not make comes empty, and is no reason.
                    if clip == nil { serverQuiet = true }
                }
                guard !Task.isCancelled else { return }
                said?(sentence)
                if let clip, !clip.isEmpty, await self.play(clip, speed: speed) { continue }
                guard !Task.isCancelled else { return }
                await self.say(sentence, voice: voice, speed: speed)
            }
            guard let self, !Task.isCancelled else { return }
            self.speaking = false
            self.reading = nil
            finished?()
        }
    }

    /// The clip for sentence `index` of the reply `key`, once it is here, or nil after `limit`.
    private func clip(_ key: String, _ index: Int, within limit: Duration) async -> Data? {
        let deadline = ContinuousClock.now + limit
        while ContinuousClock.now < deadline {
            if let clip = clips[key]?[index] { return clip }
            do { try await Task.sleep(for: .milliseconds(150)) } catch { return nil }
        }
        return clips[key]?[index]
    }

    /// Play one clip to its end; false when it cannot be played or fails on the way (the synthesizer says the sentence
    /// instead). A clip that never reports its end (an interruption) is over a moment after its length.
    private func play(_ clip: Data, speed: Double) async -> Bool {
        if let output { return await output.play(clip, speed: speed) }
        guard let player = try? AVAudioPlayer(data: clip, fileTypeHint: AVFileType.m4a.rawValue) else { return false }
        player.delegate = self
        player.enableRate = true                     // set before playing: the instance's speed, with the pitch kept
        player.rate = Float(speed)
        self.player = player
        clipFailed = false
        guard player.play() else { self.player = nil; return false }
        let length = player.duration / speed
        watchdog?.cancel()
        watchdog = Task { [weak self] in
            do { try await Task.sleep(for: .seconds(length + 3)) } catch { return }
            guard !Task.isCancelled, let self else { return }
            self.player?.stop()
            self.endSentence()
        }
        await withCheckedContinuation { sentenceDone = $0 }
        self.player = nil
        return !clipFailed
    }

    private func say(_ sentence: String, voice: AVSpeechSynthesisVoice?, speed: Double) async {
        if let output { _ = await output.say(sentence, voice: voice, speed: speed); return }
        let utterance = AVSpeechUtterance(sentence, spokenBy: voice)
        utterance.rate = VoiceSpeed.utteranceRate(speed)
        self.utterance = utterance
        armWatchdog()
        synthesizer.speak(utterance)
        await withCheckedContinuation { sentenceDone = $0 }
        self.utterance = nil
    }

    /// The current sentence is over (finished, cancelled, failed or stalled).
    private func endSentence() {
        watchdog?.cancel()
        watchdog = nil
        let done = sentenceDone
        sentenceDone = nil
        done?.resume()
    }

    private func armWatchdog() {
        watchdog?.cancel()
        watchdog = Task { [weak self] in
            do { try await Task.sleep(for: Self.stallTimeout) } catch { return }
            guard !Task.isCancelled, let self else { return }
            self.synthesizer.stopSpeaking(at: .immediate)
            self.endSentence()
        }
    }

    func stop() {
        reading?.cancel()
        reading = nil
        speaking = false
        output?.stopSpeech()
        player?.stop()
        player = nil
        synthesizer.stopSpeaking(at: .immediate)
        endSentence()
    }

    private func progressed(_ id: ObjectIdentifier) {
        guard let utterance, ObjectIdentifier(utterance) == id else { return }
        armWatchdog()
    }

    private func finished(_ id: ObjectIdentifier) {
        guard let utterance, ObjectIdentifier(utterance) == id else { return }
        endSentence()
    }

    private func clipEnded(_ id: ObjectIdentifier, successfully: Bool) {
        guard let player, ObjectIdentifier(player) == id else { return }
        if !successfully { clipFailed = true }
        endSentence()
    }
}

extension WatchSpeaker: AVSpeechSynthesizerDelegate {
    nonisolated func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer, didStart utterance: AVSpeechUtterance) {
        let id = ObjectIdentifier(utterance)
        Task { @MainActor in self.progressed(id) }
    }

    nonisolated func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer, willSpeakRangeOfSpeechString characterRange: NSRange,
                                       utterance: AVSpeechUtterance) {
        let id = ObjectIdentifier(utterance)
        Task { @MainActor in self.progressed(id) }
    }

    nonisolated func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer, didFinish utterance: AVSpeechUtterance) {
        let id = ObjectIdentifier(utterance)
        Task { @MainActor in self.finished(id) }
    }

    nonisolated func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer, didCancel utterance: AVSpeechUtterance) {
        let id = ObjectIdentifier(utterance)
        Task { @MainActor in self.finished(id) }
    }
}

extension WatchSpeaker: AVAudioPlayerDelegate {
    nonisolated func audioPlayerDidFinishPlaying(_ player: AVAudioPlayer, successfully flag: Bool) {
        let id = ObjectIdentifier(player)
        Task { @MainActor in self.clipEnded(id, successfully: flag) }
    }

    nonisolated func audioPlayerDecodeErrorDidOccur(_ player: AVAudioPlayer, error: (any Error)?) {
        let id = ObjectIdentifier(player)
        Task { @MainActor in self.clipEnded(id, successfully: false) }
    }
}
