import AVFoundation
import Foundation

// Speaking and sounding: the instance's speech rendered to PCM and played on the graph's speech
// player, and the generated working sound and earcons on their own players. All of it leaves through the graph's
// voice-processing output, so echo cancellation hears it and keeps it out of the transcript.

/// The instance's speech: each utterance rendered by the server (`ServerSpeech`) when the voice is one of its own, else
/// or when it cannot by AVSpeechSynthesizer.write(_:toBufferCallback:), and played, in the order queued, on the graph's speech player. `onStart` comes when an utterance's first buffer begins playing
/// (once all queued before it have played), `onFinish` when its last buffer has played, or when `stopAll` drops it.
/// An utterance dropped before it began gets `onFinish` only, never `onStart`, so a dropped sentence never reads as
/// speech that started. Callbacks come in order on one serial queue of their own.
public final class EngineSpeechOutput: SpeechOutput, @unchecked Sendable {
    private struct Item {
        let id: Int
        let text: String
        let onStart: @Sendable (Int) -> Void
        let onFinish: @Sendable (Int) -> Void
        var rendering = false
        var rendered = false
        var started = false
        var scheduled = 0
        var played = 0
        var framesScheduled = 0.0
        var framesPlayed = 0.0
        /// What renders it: a pace learned from one voice says nothing of another.
        var renderer = ""
        /// Part of it was never played, or never came.
        var lost = false
    }

    private let graph: VoiceAudioGraph
    /// Made when first needed, and again after a reset: never before the resets are followed, or one in between would leave
    /// a dead one.
    private var synthesizer: AVSpeechSynthesizer?
    /// Every piece of state, the synthesizer and the speech player are used on this queue only.
    private let queue = DispatchQueue(label: "shaft.voice.speech")
    private let callbacks = DispatchQueue(label: "shaft.voice.speech.callbacks")
    private var items: [Item] = []
    /// Ids of the buffers on the player, in play order; each buffer's completion pops the first.
    private var onPlayer: [(id: Int, frames: AVAudioFrameCount, drops: Int)] = []
    /// The graph's `resets` this speech is for.
    private var resets = 0
    private var converter: PCMStreamConverter?
    private var voice: AVSpeechSynthesisVoice?
    private var generation = 0
    private var held = false
    private var playedBuffer = false
    /// Frames a voice takes for a character, from the last utterance played whole.
    private var pace: (renderer: String, framesPerCharacter: Double)?
    /// The last utterance finished, and those not played whole, since the last `stopAll`.
    private var last: SpeechPosition?
    private var lost: Set<Int> = []
    /// What generates the speech when the voice is one of the server's; this device's `voice` stands in.
    private let client: APIClient?
    private var server: ServerSpeech?
    private var serverTask: Task<Void, Never>?
    /// The utterance the server is asked for has some audio: too late for the stand-in.
    private var serverAnswered = false
    private var serverFailures = 0
    private var serverRestsUntil: TimeInterval = 0
    /// A server that has sent nothing for this long does not hold the sentence back: this device says it.
    private let serverPatience: TimeInterval
    /// Two sentences in a row it could not say: this device speaks for this long before it is asked again.
    static let serverRest: TimeInterval = 10
    /// A sentence of the server's that stops coming for this long ends there.
    static let serverStall: TimeInterval = 6
    /// False for a preview: another voice would pass for the one being tried.
    private let standsIn: Bool
    /// Runs when the server could not speak a sentence.
    var onServerFailure: (@Sendable () -> Void)?
    /// Sentences rendered ahead of the one playing: a long reply is not all held in memory.
    static let ahead = 4
    /// Runs after each piece of speech played.
    var onPlayed: (@Sendable () -> Void)?
    /// Reports the utterance and frame count of a buffer whose playback completed.
    var onPlayedFrames: (@Sendable (Int, AVAudioFrameCount) -> Void)?
    /// Runs once when the first buffer is queued, including while speech is held.
    var onFirstBuffer: (@Sendable () -> Void)?
    var hasPlayedBuffer: Bool { queue.sync { playedBuffer } }

    public init(graph: VoiceAudioGraph, client: APIClient? = nil, serverPatience: TimeInterval = ServerSpeech.patience) {
        self.graph = graph
        self.client = client
        self.serverPatience = serverPatience
        standsIn = true
        followResets()
    }

    /// Speaks in `server`'s voice, with `standIn` for what it cannot say.
    init(graph: VoiceAudioGraph, server: ServerSpeech, standIn: AVSpeechSynthesisVoice?, patience: TimeInterval) {
        self.graph = graph
        client = nil
        serverPatience = patience
        standsIn = standIn != nil
        self.server = server
        voice = standIn
        followResets()
    }

    private func followResets() {
        let before = graph.addResetHandler { [weak self] count in
            guard let self else { return }
            queue.async { self.beginAnew(count) }
        }
        queue.sync { resets = max(resets, before) }          // a reset since may have been told already
    }

    /// The system restarted its audio services: what was on the player went with it, and the synthesizer is as dead as the
    /// engine. Waiting for either would hold every later sentence back. The sentence under way ends there, lost; those not
    /// begun yet are rendered again. A new generation: whatever the old engine, synthesizer or server request still sends is late.
    /// Told once the new engine runs, or cannot. `count` is that reset's own number: after another one the engine is not
    /// running yet, and what waits would be tried on it and lost, so it stays stale until that one is told.
    private func beginAnew(_ count: Int) {
        guard count > resets else { return }
        resets = count
        generation += 1
        onPlayer.removeAll()
        graph.dropSpeech()
        serverTask?.cancel()
        serverTask = nil
        converter = nil
        synthesizer = nil
        for index in items.indices {
            items[index].rendering = false
            items[index].rendered = items[index].started
            items[index].lost = items[index].started
            items[index].scheduled = 0
            items[index].played = 0
            items[index].framesScheduled = 0
            items[index].framesPlayed = 0
        }
        settle()
        renderNext()
    }

    /// The engine was made anew and `beginAnew` is on its way: until then nothing begins, ends or is counted, or a sentence
    /// not begun would pass for lost.
    private var isStale: Bool { graph.resets != resets }

    /// The voice speaking now (nil: the system default).
    public var voiceIdentifier: String? { queue.sync { voice?.identifier } }

    public func useVoice(identifier: String?, name: String?, language: VoiceLanguage) -> String? {
        let installed = identifier.flatMap { AVSpeechSynthesisVoice(identifier: $0) }
        return selectVoice(installed, standIn: nil, identifier: identifier, name: name, language: language)
    }

    public func prepareVoice(identifier: String?, name: String?, language: VoiceLanguage) async
        -> (message: String?, standInName: String?) {
        guard let identifier else {
            return (useVoice(identifier: nil, name: nil, language: language), nil)
        }
        if let speech = ServerSpeech(client: client, voice: identifier) {
            let standIn = await VoiceStandIn.best(language)
            queue.sync {
                server = speech
                voice = standIn
            }
            return (nil, nil)
        }
        let installed = AVSpeechSynthesisVoice(identifier: identifier)
        var standIn: AVSpeechSynthesisVoice?
        if installed == nil, let candidate = await VoiceStandIn.resolve(identifier: identifier) {
            standIn = AVSpeechSynthesisVoice(identifier: candidate.identifier)
        }
        let message = selectVoice(installed, standIn: standIn, identifier: identifier, name: name, language: language)
        return (message, standIn?.name)
    }

    private func selectVoice(_ installed: AVSpeechSynthesisVoice?, standIn: AVSpeechSynthesisVoice?,
                             identifier: String?, name: String?, language: VoiceLanguage) -> String? {
        let selected = installed ?? standIn ?? AVSpeechSynthesisVoice(language: language.bcp47)
        queue.sync {
            server = nil
            voice = selected
        }
        guard let identifier, installed == nil else { return nil }
        let shown = (name?.isEmpty == false ? name : nil) ?? identifier
        let speaker = standIn?.name ?? "The system voice"
        #if os(iOS)
        return "\(shown) is not on this iPhone: Settings → Accessibility → Spoken Content → Voices. "
            + "\(speaker) speaks until it is installed."
        #else
        return "\(shown) is not on this Mac: System Settings → Accessibility → Spoken Content. "
            + "\(speaker) speaks until it is installed."
        #endif
    }

    public func speak(id: Int, text: String, onStart: @escaping @Sendable (Int) -> Void,
                      onFinish: @escaping @Sendable (Int) -> Void) {
        do {
            try graph.start()
        } catch {
            queue.sync { _ = lost.insert(id) }
            callbacks.async { onFinish(id) }
            return
        }
        queue.async { [self] in
            items.append(Item(id: id, text: text, onStart: onStart, onFinish: onFinish))
            renderNext()
        }
    }

    public func stopAll() {
        queue.sync { [self] in
            generation += 1
            let dropped = items
            items.removeAll()
            onPlayer.removeAll()
            last = nil
            lost = []
            converter = nil
            serverTask?.cancel()
            serverTask = nil
            // One from before a reset is dead: a call on it may never return.
            if isStale { synthesizer = nil } else { synthesizer?.stopSpeaking(at: .immediate) }
            graph.dropSpeech()
            for item in dropped { callbacks.async { item.onFinish(item.id) } }
        }
    }

    public func hold(_ on: Bool) {
        queue.sync { [self] in
            guard on != held else { return }
            held = on
            graph.holdSpeech(on)
            if !on { settle() }                // an utterance rendered meanwhile begins now
        }
    }

    /// Tests: the one in use, if any was needed yet.
    var currentSynthesizer: AVSpeechSynthesizer? { queue.sync { synthesizer } }

    public var position: SpeechPosition? {
        queue.sync {
            guard let head = items.first, head.started else {
                return last.map { SpeechPosition(id: $0.id, fraction: $0.fraction, lost: lost) }
                    ?? lost.max().map { SpeechPosition(id: $0, fraction: nil, lost: lost) }
            }
            var whole: Double? = head.framesScheduled
            if !head.rendered {
                // Longer than the pace says: how much is still to come cannot be told.
                whole = pace.flatMap { $0.renderer == head.renderer ? $0.framesPerCharacter * Double(head.text.count) : nil }
                if let expected = whole, expected <= head.framesScheduled { whole = nil }
            }
            return SpeechPosition(id: head.id, fraction: head.lost ? nil : whole.flatMap { $0 > 0 ? head.framesPlayed / $0 : nil },
                                  lost: lost)
        }
    }

    // MARK: - On the queue

    /// Render the next utterance, if none is rendering.
    private func renderNext() {
        if isStale || items.contains(where: { $0.rendering }) { return }
        guard let index = items.firstIndex(where: { !$0.rendered }), index < Self.ahead else { return }
        items[index].rendering = true
        converter = nil
        if let server, VoiceClock.now() >= serverRestsUntil || !standsIn {
            renderOnServer(items[index], with: server)
        } else {
            renderHere(items[index])
        }
    }

    private func renderOnServer(_ item: Item, with server: ServerSpeech) {
        let current = generation
        setRenderer("server " + server.voice, of: item.id)
        serverAnswered = false
        let task = Task { [weak self] in
            var failed = false
            do {
                for try await piece in server.speak(item.text) {
                    guard let self else { return }
                    self.queue.async {
                        guard current == self.generation, self.rendersOnServer(item.id),
                              let buffer = piece.buffer else { return }
                        self.serverAnswered = true
                        self.received(buffer, generation: current)
                    }
                }
            } catch {
                failed = true
            }
            guard let self else { return }
            self.queue.async { [failed] in self.serverEnded(item, failed: failed, generation: current) }
        }
        serverTask = task
        watch(item, waited: 0, task: task, generation: current)
    }

    /// How often the wait for the server is looked at.
    private static let watchEvery: TimeInterval = 0.1

    /// Give up on the server once its silence has been heard for too long: `serverPatience` before a sentence,
    /// `serverStall` inside one. What was queued before still playing, or the speech held, is no silence.
    private func watch(_ item: Item, waited: TimeInterval, task: Task<Void, Never>, generation: Int) {
        queue.asyncAfter(deadline: .now() + Self.watchEvery) { [weak self] in
            guard let self, generation == self.generation, self.rendersOnServer(item.id) else { return }
            let silent = self.onPlayer.isEmpty && (!self.held || self.onFirstBuffer != nil) && !self.graph.isInterrupted
            let waited = silent ? waited + Self.watchEvery : 0
            guard waited >= (self.serverAnswered ? Self.serverStall : self.serverPatience) else {
                return self.watch(item, waited: waited, task: task, generation: generation)
            }
            task.cancel()
            self.serverEnded(item, failed: true, generation: generation)
        }
    }

    private func rendersOnServer(_ id: Int) -> Bool {
        serverTask != nil && items.first(where: { $0.rendering })?.id == id
    }

    /// The server's last word on an utterance. With nothing heard of it, this device says it; one cut short ends there.
    private func serverEnded(_ item: Item, failed: Bool, generation: Int) {
        guard generation == self.generation, !isStale, rendersOnServer(item.id) else { return }
        serverTask = nil
        serverFailures = failed ? serverFailures + 1 : 0
        if serverFailures >= 2 { serverRestsUntil = VoiceClock.now() + Self.serverRest }
        if failed, let onServerFailure { callbacks.async { onServerFailure() } }
        if failed && !serverAnswered && standsIn {
            renderHere(item)
        } else {
            if failed, let index = items.firstIndex(where: { $0.id == item.id }) { items[index].lost = true }
            endRendering(generation: generation)
        }
    }

    private func renderHere(_ item: Item) {
        setRenderer(voice?.identifier ?? "default", of: item.id)
        let utterance = AVSpeechUtterance(item.text, spokenBy: voice)
        let current = generation, synthesizer = synthesizer ?? AVSpeechSynthesizer()
        self.synthesizer = synthesizer
        synthesizer.write(utterance) { [weak self] buffer in
            guard let self else { return }
            // A copy goes to the queue, so nothing depends on whether the synthesizer reuses its buffers.
            nonisolated(unsafe) let copy = Self.copy(buffer)
            self.queue.async { self.received(copy, generation: current) }
        }
    }

    private func setRenderer(_ renderer: String, of id: Int) {
        if let index = items.firstIndex(where: { $0.id == id }) { items[index].renderer = renderer }
    }

    /// One buffer from the synthesizer: an empty one ends the utterance.
    private func received(_ buffer: AVAudioBuffer, generation: Int) {
        guard generation == self.generation, !isStale, let index = items.firstIndex(where: { $0.rendering }) else { return }
        if let pcm = buffer as? AVAudioPCMBuffer, pcm.frameLength > 0 {
            if converter == nil || converter?.from != pcm.format {
                converter = PCMStreamConverter(from: pcm.format, to: VoiceAudioGraph.playerFormat)
            }
            if let out = converter?.convert(pcm) { enqueue(out, index: index, generation: generation) }
            settle()
            return
        }
        endRendering(generation: generation)
    }

    private func endRendering(generation: Int) {
        guard let index = items.firstIndex(where: { $0.rendering }) else { return }
        if let tail = converter?.flush() { enqueue(tail, index: index, generation: generation) }
        items[index].rendering = false
        items[index].rendered = true
        settle()
        renderNext()
    }

    /// Put one converted buffer on the speech player; its completion settles the queue. With the graph stopped
    /// under it, the buffer counts as played: there is nothing to play it on.
    private func enqueue(_ pcm: AVAudioPCMBuffer, index: Int, generation: Int) {
        items[index].scheduled += 1
        items[index].framesScheduled += Double(pcm.frameLength)
        let drops = graph.queueSpeech(pcm, count: onPlayer.count + 1, held: held, resets: resets) { [weak self] in
            guard let self else { return }
            self.queue.async { self.played(generation: generation) }
        }
        guard let drops else {
            if isStale { return }
            items[index].played += 1
            items[index].lost = true
            return
        }
        onPlayer.append((items[index].id, pcm.frameLength, drops))
        if let onFirstBuffer {
            self.onFirstBuffer = nil
            callbacks.async { onFirstBuffer() }
        }
    }

    /// An empty buffer (the end of an utterance) as is, else a copy of the synthesizer's buffer.
    private static func copy(_ buffer: AVAudioBuffer) -> AVAudioBuffer {
        guard let pcm = buffer as? AVAudioPCMBuffer, pcm.frameLength > 0,
              let copy = AVAudioPCMBuffer(pcmFormat: pcm.format, frameCapacity: pcm.frameLength) else { return buffer }
        copy.frameLength = pcm.frameLength
        let from = UnsafeMutableAudioBufferListPointer(UnsafeMutablePointer(mutating: pcm.audioBufferList))
        let to = UnsafeMutableAudioBufferListPointer(copy.mutableAudioBufferList)
        for (source, target) in zip(from, to) {
            guard let data = source.mData, let destination = target.mData else { continue }
            memcpy(destination, data, Int(min(source.mDataByteSize, target.mDataByteSize)))
        }
        return copy
    }

    private func played(generation: Int) {
        guard generation == self.generation, !isStale, !onPlayer.isEmpty else { return }
        playedBuffer = true
        let buffer = onPlayer.removeFirst()
        if let index = items.firstIndex(where: { $0.id == buffer.id }) {
            items[index].played += 1
            // An engine the system stopped drops what it had, and says it played.
            if buffer.drops == graph.dropCount, graph.isRunning || graph.isInterrupted {
                items[index].framesPlayed += Double(buffer.frames)
            } else {
                items[index].lost = true
            }
        }
        graph.speechQueued(onPlayer.count)             // told last: a repair that waited may stop the player now
        if let onPlayed { callbacks.async { onPlayed() } }
        if let onPlayedFrames { callbacks.async { onPlayedFrames(buffer.id, buffer.frames) } }
        settle()
    }

    /// Fire what is now true, in queue order: the head starts when its first buffer is first on the player (or it
    /// rendered to nothing), and finishes when it is rendered and all its buffers have played.
    private func settle() {
        while !isStale, let head = items.first {
            if !head.started {
                let firstOnPlayer = onPlayer.first?.id == head.id
                // Rendered to nothing, or while the engine was down: there is nothing of it left to play.
                let empty = head.rendered && head.played == head.scheduled
                guard (firstOnPlayer && !held) || empty else { return }
                items[0].started = true
                callbacks.async { head.onStart(head.id) }
            }
            guard head.rendered, head.played == head.scheduled else { return }
            if head.lost {
                lost.insert(head.id)
            } else if head.text.count >= 20 {
                pace = (head.renderer, head.framesPlayed / Double(head.text.count))
            }
            last = SpeechPosition(id: head.id, fraction: head.lost ? nil : 1)
            items.removeFirst()
            callbacks.async { head.onFinish(head.id) }
            renderNext()
        }
    }
}

/// The working sound, the waiting sound and the state earcons, generated as PCM (no audio assets): a soft low pulse
/// that loops without a seam while a tool runs, a soft tick that loops while the reply is silent, both ducked by 12 dB
/// while the operator talks, and a short distinct earcon per state. The two loops share one player: the working sound
/// wins while both are on, so the order the switches come in never matters.
public final class GeneratedVoiceSounds: VoiceSounds, @unchecked Sendable {
    /// One loop of the working sound, seconds.
    static let loopSeconds: Double = 1.2
    /// One loop of the waiting sound, seconds: one tick, then quiet.
    static let waitingLoopSeconds: Double = 2.0

    enum Loop { case working, waiting }
    /// −12 dB while the operator talks.
    static let duckGain: Float = 0.251_188_64

    private let graph: VoiceAudioGraph
    /// State and the two players are used on this queue only.
    private let queue = DispatchQueue(label: "shaft.voice.sounds")
    private var volume: Float
    private var ducked = false
    private var workingOn = false
    private var waitingOn = false
    /// The loop queued on the player now.
    private var playing: Loop?
    private let loop = GeneratedVoiceSounds.workingLoop(sampleRate: VoiceAudioGraph.playerFormat.sampleRate)
    private let waitingTicks = GeneratedVoiceSounds.waitingLoop(sampleRate: VoiceAudioGraph.playerFormat.sampleRate)

    public init(graph: VoiceAudioGraph, volume: Float = VoiceTuning().workingVolume) {
        self.graph = graph
        self.volume = min(max(volume, 0), 1)
    }

    /// Whether the working sound is on.
    public var isWorking: Bool { queue.sync { workingOn } }

    /// Whether the waiting sound is on.
    public var isWaiting: Bool { queue.sync { waitingOn } }

    /// The loop the player has queued now (the working sound wins).
    var playingLoop: Loop? { queue.sync { playing } }

    /// The working player's gain now: the volume, less 12 dB while ducked.
    public var workingGain: Float { queue.sync { gain } }

    /// The switch is kept even when the graph cannot start now: the loop plays at the next sound that starts it (an
    /// earcon, the other switch) or when the graph runs again by itself (`resumeLoops`).
    public func working(_ on: Bool) {
        queue.sync { workingOn = on }
        if on, (try? graph.start()) == nil { return }
        queue.sync { reconcile() }
    }

    public func waiting(_ on: Bool) {
        queue.sync { waitingOn = on }
        if on, (try? graph.start()) == nil { return }
        queue.sync { reconcile() }
    }

    /// After the graph ran again by itself (the system had stopped the engine, and the player lost its loop): queue
    /// again the loop that is on, if any. It never starts the graph: one its owner stopped meanwhile stays stopped.
    public func resumeLoops() {
        queue.sync {
            guard (workingOn || waitingOn) && graph.isRunning else { return }
            reconcile()
        }
    }

    /// On `queue`: the player loops what is on now. Already looping it: nothing to do. On but silent (the graph was
    /// stopped under it): queued again.
    private func reconcile() {
        let want: Loop? = workingOn ? .working : (waitingOn ? .waiting : nil)
        guard let want else {
            if playing != nil { graph.workingPlayer.stop() }
            playing = nil
            return
        }
        if want == playing && graph.workingPlayer.isPlaying { return }
        // Not taken during a call: `resumeLoops` queues it after.
        playing = graph.queueSound(want == .working ? loop : waitingTicks, on: \.workingPlayer,
                                   options: [.loops, .interrupts], volume: gain) ? want : nil
    }

    public func duckWorking(_ ducked: Bool) {
        queue.sync {
            self.ducked = ducked
            graph.workingPlayer.volume = gain
        }
    }

    public func setWorkingVolume(_ volume: Float) {
        queue.sync {
            self.volume = min(max(volume, 0), 1)
            graph.workingPlayer.volume = gain
        }
    }

    private var gain: Float { volume * (ducked ? Self.duckGain : 1) }

    public func earcon(_ state: VoiceState) {
        guard let buffer = Self.earconBuffer(state, sampleRate: VoiceAudioGraph.playerFormat.sampleRate),
              (try? graph.start()) != nil else { return }
        queue.sync {
            _ = graph.queueSound(buffer, on: \.earconPlayer, options: [.interrupts])
            reconcile()             // a loop switched on while the graph could not start plays now
        }
    }

    // MARK: - Generated audio

    /// One loop of the working sound: a 110 Hz tone with a soft octave, its loudness swelling and easing once per
    /// loop and never reaching silence. Whole cycles of every partial and of the swell fit the loop, so its end runs
    /// into its start without a click.
    static func workingLoop(sampleRate: Double) -> AVAudioPCMBuffer {
        let frames = Int((loopSeconds * sampleRate).rounded())
        let buffer = AVAudioPCMBuffer(pcmFormat: VoiceAudioGraph.playerFormat, frameCapacity: AVAudioFrameCount(frames))!
        buffer.frameLength = AVAudioFrameCount(frames)
        let channel = buffer.floatChannelData![0]
        for frame in 0..<frames {
            let t = Double(frame) / sampleRate
            let swell = 0.65 - 0.35 * cos(2 * Double.pi * t / loopSeconds)
            let tone = sin(2 * Double.pi * 110 * t) + 0.3 * sin(2 * Double.pi * 220 * t)
            channel[frame] = Float(0.3 * swell * tone / 1.3)
        }
        return buffer
    }

    /// One loop of the waiting sound: a soft, short tick (D5 with a faint octave, 5 ms rise, quick decay to nothing),
    /// then quiet to the loop's end, so the loop runs into itself without a click and the silence reads as waiting.
    static func waitingLoop(sampleRate: Double) -> AVAudioPCMBuffer {
        let frames = Int((waitingLoopSeconds * sampleRate).rounded())
        let buffer = AVAudioPCMBuffer(pcmFormat: VoiceAudioGraph.playerFormat, frameCapacity: AVAudioFrameCount(frames))!
        buffer.frameLength = AVAudioFrameCount(frames)
        let channel = buffer.floatChannelData![0]
        let tick = waitingTick(sampleRate: sampleRate)
        for frame in 0..<frames {
            channel[frame] = frame < tick.count ? tick[frame] : 0
        }
        return buffer
    }

    static let waitingTickFrequencies = [587.33, 1174.66]
    static let waitingTickDuration: TimeInterval = 0.12

    private static func waitingTick(sampleRate: Double) -> [Float] {
        let frames = Int((waitingTickDuration * sampleRate).rounded())
        return (0..<frames).map { frame in
            let t = Double(frame) / sampleRate
            let envelope = min(1, t / 0.005) * exp(-t / 0.03) * (1 - Double(frame) / Double(frames))
            let tone = sin(2 * Double.pi * waitingTickFrequencies[0] * t)
                + 0.2 * sin(2 * Double.pi * waitingTickFrequencies[1] * t)
            return Float(0.4 * envelope * tone / 1.2)
        }
    }

    /// Capture timestamps can straddle the playback onset and include output buffering and room decay.
    public static func waitingTickPickup(at start: TimeInterval) -> ClosedRange<TimeInterval> {
        (start - 0.05)...(start + waitingTickDuration + 0.3)
    }

    public static func waitingTickWAV() -> Data? {
        var clip = DictationClip()
        clip.append(waitingTick(sampleRate: Double(DictationClip.sampleRate)))
        return clip.wavData(minDuration: waitingTickDuration)
    }

    /// A short earcon per state (nil for idle): rising for listening, a soft tick for you talking, a low pair for
    /// thinking, a single bell-like note for speaking, falling for ended.
    static func earconBuffer(_ state: VoiceState, sampleRate: Double) -> AVAudioPCMBuffer? {
        let notes: [(hz: Double, seconds: Double)]
        switch state {
        case .idle: return nil
        case .listening: notes = [(660, 0.09), (880, 0.12)]
        case .userTalking: notes = [(990, 0.05)]
        case .thinking: notes = [(440, 0.08), (392, 0.12)]
        case .speaking: notes = [(784, 0.14)]
        case .ended: notes = [(880, 0.09), (587, 0.16)]
        }
        let total = notes.reduce(0) { $0 + Int(($1.seconds * sampleRate).rounded()) }
        guard let buffer = AVAudioPCMBuffer(pcmFormat: VoiceAudioGraph.playerFormat,
                                            frameCapacity: AVAudioFrameCount(total)),
              let channel = buffer.floatChannelData?[0] else { return nil }
        buffer.frameLength = AVAudioFrameCount(total)
        var offset = 0
        for note in notes {
            let frames = Int((note.seconds * sampleRate).rounded())
            for frame in 0..<frames {
                let t = Double(frame) / sampleRate
                // A quick rise and an easing fall, so no note clicks.
                let envelope = min(1, t / 0.008) * pow(1 - Double(frame) / Double(frames), 2)
                channel[offset + frame] = Float(0.25 * envelope * sin(2 * Double.pi * note.hz * t))
            }
            offset += frames
        }
        return buffer
    }
}
