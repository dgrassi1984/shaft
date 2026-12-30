import AVFoundation
import Foundation
import Speech

// The voice engine's audio (M2 lane D). One AVAudioEngine carries everything: the microphone with
// voice processing (echo cancellation), the instance's speech, the working sound and the earcons. Speech and sounds
// go out through the same voice-processing output the microphone listens past, so echo cancellation removes them from
// what the transcriber hears. This file: the graph, its errors, the permissions and the device's voice list.
// VoiceAudioSources.swift hears; VoiceAudioOutput.swift speaks and sounds.

/// Why the voice audio could not do what was asked, in words for the voice screen.
public enum VoiceAudioError: Error, LocalizedError, Equatable, Sendable {
    /// The on-device speech model for this language is not installed; nothing is downloaded behind the operator's back.
    case transcriberModelMissing(VoiceLanguage)
    /// This device has no on-device transcriber at all.
    case transcriberUnavailable
    /// The transcriber offered no audio format to feed it.
    case noAnalyzerFormat
    /// A silent graph (tests) never touches the microphone.
    case silentGraphHasNoMicrophone
    /// A recorded file for the test hook could not be read.
    case unreadableAudio(String)
    /// The audio engine would not start.
    case engineFailed(String)

    public var errorDescription: String? {
        switch self {
        case .transcriberModelMissing(let language):
            let name = language == .en ? "English" : "Italian"
            return "The on-device speech model for \(name) (\(language.localeIdentifier)) is not installed, so voice "
                + "cannot hear you in \(name). Download it from the voice screen (a system download, only when you "
                + "tap Download), or install it from Dictation in the system settings."
        case .transcriberUnavailable:
            return "On-device speech recognition is not available on this device."
        case .noAnalyzerFormat:
            return "The speech recogniser offered no audio format to listen in."
        case .silentGraphHasNoMicrophone:
            return "This audio graph is silent (a test graph): it never uses the microphone."
        case .unreadableAudio(let path):
            return "Could not read the audio file \(path)."
        case .engineFailed(let message):
            return "The audio engine did not start: \(message)"
        }
    }
}

/// The one audio engine of a voice session: the microphone input with voice processing (echo cancellation), and three
/// players into the main mixer — the instance's speech, the working sound, the earcons. `silent` (tests): the main
/// mixer's output volume is 0 and the input node is never touched, so nothing is heard and no microphone permission
/// is asked. On iOS the audio session is `.playAndRecord` / `.voiceChat` while the graph runs (`.default` with no echo
/// cancellation: dictation).
///
/// The graph keeps itself going while a session runs (M3):
/// - an engine configuration change (the system stopped the engine because a device's format changed: AirPods in or
///   out, another input picked on the Mac) starts the engine again. A microphone tap made with `installMicrophoneTap`
///   is installed again in the input's new format (a tap installed on the input node directly keeps its old one).
/// - on iOS, a route change that adds or removes a device runs the engine again on the new route;
/// - on iOS, an interruption (a call, Siri, an alarm) pauses the graph; when it ends and the system says the app may
///   resume, the graph runs again. When the system says not to, it stays paused until the next `start()` (the next
///   sentence spoken, or the operator's next action).
///
/// What the players had queued: an engine the system stopped has dropped it (each buffer's completion fires, so a
/// sentence cut short counts as played). Those players are stopped too, so `isPlaying` tells the truth, and the
/// handlers added with `addRestartHandler` run so their owners queue again what should still sound (the working
/// loop). An engine the graph only paused (an interruption, a route change it was still running through) keeps it,
/// and plays on from where it was.
///
/// After every start the graph reads back whether echo cancellation is still on, and turns it on again when it is not:
/// once for each start, never under speech still to be said, and `repairLimit` times in all, since turning it on can
/// itself stop an engine (the watch once started its engine again without end).
///
/// When iOS restarts its audio services, every audio object from before is dead. The engine and its players are then made
/// anew (`mediaServicesReset`), once for each time it happens. What was queued on the old ones is lost, and the microphone's
/// owner is told, so that it listens afresh.
public final class VoiceAudioGraph: @unchecked Sendable {
    /// Every player plays this format: mono, 48 kHz, float. Speech and sounds are converted or generated in it.
    static let playerFormat = AVAudioFormat(standardFormatWithSampleRate: 48_000, channels: 1)!

    public let silent: Bool
    /// Voice processing on the microphone (echo cancellation), for a voice session that speaks while it listens. Off
    /// for dictation, which plays nothing: voice processing would duck every other app's sound while you dictate.
    public let echoCancellation: Bool
    /// Only plays, within an audio session its owner holds (read aloud): no microphone, no session of its own.
    let playbackOnly: Bool
    /// The engine and what is attached to it: replaced together.
    private struct Nodes {
        let engine = AVAudioEngine()
        let speech = AVAudioPlayerNode()
        let working = AVAudioPlayerNode()
        let earcon = AVAudioPlayerNode()
        let speed: AVAudioUnitTimePitch = {
            let unit = AVAudioUnitTimePitch()
            unit.bypass = true
            return unit
        }()
    }
    /// Guards `nodes` alone, so that they can be read with or without `lock`; nothing is called while it is held.
    private let nodesLock = NSLock()
    private var nodes = Nodes()
    var engine: AVAudioEngine { nodesLock.withLock { nodes.engine } }
    var speechPlayer: AVAudioPlayerNode { nodesLock.withLock { nodes.speech } }
    var workingPlayer: AVAudioPlayerNode { nodesLock.withLock { nodes.working } }
    var earconPlayer: AVAudioPlayerNode { nodesLock.withLock { nodes.earcon } }
    /// Between the speech player and the mixer: the instance's speech speed (§17) for every voice that plays here,
    /// the server's and this device's alike, with the pitch kept. Bypassed at normal speed.
    var speechSpeed: AVAudioUnitTimePitch { nodesLock.withLock { nodes.speed } }

    private let lock = NSLock()
    private var built = false
    /// The graph is meant to run: between `start()` and `stop()`, whatever the system did to the engine meanwhile.
    private var running = false
    #if os(macOS)
    private var microphoneRetired = false
    #endif
    /// An interruption paused the graph and the system has not said it may resume.
    private var interrupted = false
    /// The microphone tap the graph keeps installed in the input's current format (`installMicrophoneTap`), and that
    /// format.
    private var microphoneTap: (@Sendable (AVAudioPCMBuffer) -> Void)?
    private var tapFormat: AVAudioFormat?
    /// Restarts done after a configuration or route change, or an interruption's end (for tests and the log).
    private var restartCount = 0
    private var microphoneLost: (@Sendable () -> Void)?
    public var onMicrophoneLost: (@Sendable () -> Void)? {
        get { lock.withLock { microphoneLost } }
        set { lock.withLock { microphoneLost = newValue } }
    }
    private var restartHandlers: [@Sendable () -> Void] = []
    /// How often the engine was made anew, and who must forget what the old players had.
    private var resetCount = 0
    /// The players are attached, the speech player to its speed unit: only then may speech be queued.
    private var connected = false
    /// A reset during a call: the microphone's owner is told once the graph runs again.
    private var lossUntold = false
    private var speed = VoiceSpeed.normal
    private var resetHandlers: [@Sendable (Int) -> Void] = []
    /// How much of what plays is left in the microphone; nil without echo cancellation or without a microphone.
    private let echo: EchoMeter?
    static let repairLimit = 3
    /// Tries, and those that turned it on.
    private var repairAttempts = 0
    private var repairCount = 0
    /// A repair waits for the speech on the player to end, and how many buffers of it there are.
    private var repairWaits = false
    var speechQueued = 0
    private var audioChanged: (@Sendable (VoiceAudioRow.Why) -> Void)?
    /// Told after the engine started, ran again or took another route: the voice log keeps the audio's state then.
    var onAudioChange: (@Sendable (VoiceAudioRow.Why) -> Void)? {
        get { lock.withLock { audioChanged } }
        set { lock.withLock { audioChanged = newValue } }
    }
    private var resumedAt: TimeInterval?
    /// The one-minute try: a start during a call fails instead of resuming, as voice mode's does.
    var refusesToResume = false
    /// Tests: how many tries to run again after a reset fail.
    var failingRestarts = 0
    /// Tests: stands in for the input node of a silent graph, whose echo cancellation is on or off.
    var cancellationForTests: (isOn: @Sendable () -> Bool, turnOn: @Sendable () -> Void)?
    /// Tests: runs between seeing the engine run and queueing a piece of speech on it, under the lock.
    var whileQueueingForTests: (@Sendable () -> Void)?
    /// The system stopped the engine and the players were stopped for it, and the restart handlers have not run since:
    /// kept across a start that failed, so the start that succeeds still runs them.
    private var drops = 0
    private var playersDropped = false
    /// The speech waits where it is (`holdSpeech`), and whether it was let go while the engine was not running: the next
    /// start plays it on.
    private var speechHeld = false
    private var speechToResume = false
    /// Tests: this many engine starts fail before one is tried for real.
    var failingStarts = 0
    /// System notifications and restart handlers run here, one at a time and never on the thread that posted them or
    /// under the lock: a change can be posted while `start()` holds it.
    private let changes: OperationQueue = {
        let queue = OperationQueue()
        queue.maxConcurrentOperationCount = 1
        queue.qualityOfService = .userInitiated
        queue.name = "shaft.voice.graph.changes"
        return queue
    }()
    private var observers: [NSObjectProtocol] = []

    public init(silent: Bool = false, echoCancellation: Bool = true) {
        self.silent = silent
        self.echoCancellation = echoCancellation
        playbackOnly = false
        echo = echoCancellation && !silent ? EchoMeter() : nil
        observe()
    }

    init(playbackOnly: Bool) {
        silent = false
        echoCancellation = false
        self.playbackOnly = playbackOnly
        echo = nil
        observe()
    }

    deinit {
        for observer in observers { NotificationCenter.default.removeObserver(observer) }
    }

    /// How fast speech plays (§17): 1 is normal, kept within `VoiceSpeed.range`. Takes effect at once, even mid-sentence.
    public var speechRate: Double {
        get { lock.withLock { speed } }
        set {
            lock.withLock {
                speed = VoiceSpeed.clamped(newValue)
                Self.set(speed, on: speechSpeed)
            }
        }
    }

    private static func set(_ speed: Double, on unit: AVAudioUnitTimePitch) {
        unit.rate = Float(speed)
        unit.bypass = speed == VoiceSpeed.normal
    }

    /// Whether the engine runs now.
    public var isRunning: Bool { lock.withLock { running && engine.isRunning } }

    /// Whether an interruption (a call, Siri) holds the graph paused now.
    public var isInterrupted: Bool { lock.withLock { interrupted } }

    /// How many times the graph ran again by itself after a change (configuration, route, an interruption's end).
    public var restarts: Int { lock.withLock { restartCount } }

    /// `handler` runs (on a queue of the graph's own) each time the graph runs again after the system had stopped the
    /// engine, which dropped what the players had queued: queue again what should still sound.
    public func addRestartHandler(_ handler: @escaping @Sendable () -> Void) {
        lock.withLock { restartHandlers.append(handler) }
    }

    /// `handler` runs each time the engine was made anew: nothing queued on the players from before will play, and no
    /// completion of theirs can be waited for.
    /// Gives `resets` as it was then: each later one is told, with its own number (another may have come since).
    func addResetHandler(_ handler: @escaping @Sendable (Int) -> Void) -> Int {
        lock.withLock {
            resetHandlers.append(handler)
            return resetCount
        }
    }

    /// Queue a sound of its own on one of the players and play it, if the engine runs. In one step under the lock: a player
    /// not connected yet, or one on a stopped engine, takes the app down.
    func queueSound(_ buffer: AVAudioPCMBuffer, on player: KeyPath<VoiceAudioGraph, AVAudioPlayerNode>,
                    options: AVAudioPlayerNodeBufferOptions, volume: Float? = nil) -> Bool {
        lock.withLock {
            let player = self[keyPath: player]
            guard built, running, engine.isRunning else {
                if running {
                    player.stop()                  // or what it played before the call would go on after it
                    playersDropped = true          // the next start asks for what should sound then
                }
                return false
            }
            if let volume { player.volume = volume }
            player.scheduleBuffer(buffer, at: nil, options: options)
            if !player.isPlaying { player.play() }
            return true
        }
    }

    /// Start the engine (idempotent). Voice processing is switched on before the first start, as the input node needs.
    /// After an interruption the system did not end with "resume", this is what resumes; after the system stopped
    /// the engine, this runs it again even before its configuration change is handled.
    public func start() throws { try start(telling: .start) }

    private func start(telling why: VoiceAudioRow.Why) throws {
        let repaired = repairs
        let dropped: Bool? = try lock.withLock {
            #if os(macOS)
            guard !microphoneRetired else { throw CancellationError() }
            #endif
            if running && !interrupted && engine.isRunning { return nil }
            // Stopped by its owner, or called, since the reset: that stands.
            if why == .reset && (!running || interrupted) {
                if running && !connected {         // the call came after the reset: as for a reset during a call
                    attachPlayers()
                    lossUntold = true
                }
                return nil
            }
            if why == .reset && failingRestarts > 0 {
                failingRestarts -= 1
                throw VoiceAudioError.engineFailed("the audio services are not back")
            }
            if refusesToResume && interrupted { throw VoiceAudioError.engineFailed("the audio was interrupted") }
            try activateSession()
            #if os(iOS)
            defer {
                if !running, !playbackOnly {
                    try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
                }
            }
            #endif
            try buildIfNeeded()
            engine.mainMixerNode.outputVolume = silent ? 0 : 1
            // Running and not paused by us, yet stopped: the system stopped it, and the players' audio is gone.
            if running && !interrupted && stopDroppedPlayers() { playersDropped = true }
            refreshMicrophoneTap()
            try startCancelling()
            running = true
            interrupted = false
            return takeDropped()
        }
        guard let dropped else { return }
        if dropped { runRestartHandlers() }
        tellChange(why, repaired: repaired)
        tellLoss()
    }

    /// Under `lock`: before the first start, and the first after a reset.
    private func buildIfNeeded() throws {
        guard !built else { return }
        if !silent && echoCancellation {
            do {
                try engine.inputNode.setVoiceProcessingEnabled(true)
            } catch {
                throw VoiceAudioError.engineFailed("voice processing: \(error.localizedDescription)")
            }
        }
        attachPlayers()
        engine.connect(speechSpeed, to: engine.mainMixerNode, format: Self.playerFormat)
        for player in [workingPlayer, earconPlayer] {
            engine.connect(player, to: engine.mainMixerNode, format: Self.playerFormat)
        }
        if let echo {
            // Speech as it leaves for the speaker, speed and all: its format never changes, whatever the route.
            speechSpeed.installTap(onBus: 0, bufferSize: 4096, format: Self.playerFormat) { buffer, when in
                echo.playing(buffer, at: Self.start(of: buffer, when))
            }
        }
        built = true
    }

    /// Under `lock`: what speech needs to be queued, and no more. After a reset during a call it is queued before anything
    /// may start, and reaching for the mixer or the output while the session is inactive may raise.
    private func attachPlayers() {
        guard !connected else { return }
        for player in [speechPlayer, workingPlayer, earconPlayer] { engine.attach(player) }
        engine.attach(speechSpeed)
        engine.connect(speechPlayer, to: speechSpeed, format: Self.playerFormat)
        connected = true
    }

    private func tellLoss() {
        guard lock.withLock({ lossUntold }) else { return }
        changes.addOperation { [weak self] in
            if let self, lock.withLock({ self.lossUntold }) { reportMicrophoneLost() }
        }
    }

    /// `why`, or that echo cancellation had been lost and was turned on again since `repaired`.
    private func tellChange(_ why: VoiceAudioRow.Why, repaired: Int) {
        let (handler, count) = lock.withLock { (audioChanged, repairCount) }
        handler?(count > repaired ? .repair : why)
    }

    /// How many times echo cancellation was found off and turned on again (tries that failed are not counted).
    var repairs: Int { lock.withLock { repairCount } }

    /// When a tapped buffer began, on VoiceClock.
    private static func start(of buffer: AVAudioPCMBuffer, _ when: AVAudioTime) -> TimeInterval {
        when.isHostTimeValid ? AVAudioTime.seconds(forHostTime: when.hostTime)
            : VoiceClock.now() - Double(buffer.frameLength) / buffer.format.sampleRate
    }

    /// Stop the engine and every player (idempotent). On iOS the audio session is released for other apps.
    public func stop() {
        lock.withLock {
            lossUntold = false
            guard running else { return }
            for player in [speechPlayer, workingPlayer, earconPlayer] { player.stop() }
            engine.stop()
            running = false
            interrupted = false
            speechHeld = false
            speechToResume = false
            resumedAt = nil
            #if os(iOS)
            if !playbackOnly {
                try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
            }
            #endif
        }
    }

    /// Where the sound goes and comes from now ("Speaker < MicrophoneBuiltIn"), for the voice log; nil on the Mac.
    static var routeName: String? {
        #if os(iOS)
        let route = AVAudioSession.sharedInstance().currentRoute
        return route.outputs.map(\.portType.rawValue).joined(separator: "+") + " < "
            + route.inputs.map(\.portType.rawValue).joined(separator: "+")
        #else
        return nil
        #endif
    }

    /// The device's volume, 0…1; nil on the Mac.
    static var playbackVolume: Double? {
        #if os(iOS)
        return Double(AVAudioSession.sharedInstance().outputVolume)
        #else
        return nil
        #endif
    }

    /// Pause the speech player in place, or let it play on: at once, or with a call under way once the engine runs again.
    func holdSpeech(_ on: Bool) {
        lock.withLock {
            guard on != speechHeld else { return }
            speechHeld = on
            speechToResume = !on && !(running && engine.isRunning)
            resumedAt = on ? nil : VoiceClock.now()
            if on { speechPlayer.pause() } else if !speechToResume { speechPlayer.play() }
        }
    }

    /// The input node, for the microphone tap. Never called on a silent graph.
    func microphoneNode() throws -> AVAudioInputNode {
        if silent || playbackOnly { throw VoiceAudioError.silentGraphHasNoMicrophone }
        try start()
        return engine.inputNode
    }

    /// Hear the microphone: `onBuffer` gets each buffer in the input's own format. The graph keeps this tap and
    /// installs it again, in the new format, whenever it runs again after a device change (AirPods' microphone has
    /// another format than the built-in one), so hearing goes on. A silent graph refuses.
    func installMicrophoneTap(_ onBuffer: @escaping @Sendable (AVAudioPCMBuffer) -> Void) throws {
        _ = try microphoneNode()
        let installed = lock.withLock {
            #if os(macOS)
            guard !microphoneRetired else { return false }
            #endif
            microphoneTap = onBuffer
            tapFormat = nil
            guard built else { return true }       // made anew since: the start under way installs it
            engine.inputNode.removeTap(onBus: 0)
            refreshMicrophoneTap()
            return true
        }
        guard installed else { throw CancellationError() }
    }

    /// Stop hearing the microphone (safe when not hearing).
    func removeMicrophoneTap() {
        lock.withLock {
            guard microphoneTap != nil else { return }
            microphoneTap = nil
            tapFormat = nil
            if built { engine.inputNode.removeTap(onBus: 0) }
        }
    }

    #if os(macOS)
    /// Release input now and prevent a transcriber still starting from reopening this graph.
    public func retireMicrophone() {
        lock.withLock { microphoneRetired = true }
        removeMicrophoneTap()
        stop()
    }
    #endif

    // MARK: - Changes the system makes (M3)

    /// The engine stopped itself because a device's format changed: start it again with what is there now.
    func configurationChanged() {
        restart(reason: "configuration change")
    }

    /// A device came or went (iOS route change): run again on the new route. A route change of our own (the category
    /// set at start, an override) needs nothing unless it left the engine stopped.
    func routeChanged(deviceChanged: Bool) {
        let stalled = lock.withLock { running && !interrupted && !engine.isRunning }
        guard deviceChanged || stalled else {
            if lock.withLock({ running && !interrupted }) { tellChange(.route, repaired: repairs) }
            return
        }
        restart(reason: deviceChanged ? "route change" : "route change left the engine stopped", telling: .route)
    }

    /// iOS restarted its audio services: make the engine and the players anew, and run again if it was running. During a
    /// call it waits for the next `start()`, as after any interruption. The old ones are not even stopped: they are dead, and
    /// a call to one may fail or never return.
    func mediaServicesReset() {
        let old = nodesLock.withLock { nodes }     // let go at the end, outside the locks: its last callbacks may be running
        defer { withExtendedLifetime(old) {} }
        let (count, handlers, resumes): (Int, [@Sendable (Int) -> Void], Bool) = lock.withLock {
            let fresh = Nodes()
            Self.set(speed, on: fresh.speed)
            nodesLock.withLock {
                nodes = fresh
            }
            built = false
            connected = false
            if playbackOnly { running = false }     // its owner's session went too: only its owner starts it again
            if running && interrupted { attachPlayers() }          // no start before the call ends
            tapFormat = nil                        // the microphone tap is installed on the new input at the next start
            repairWaits = false
            speechQueued = 0
            speechToResume = false
            lossUntold = running && interrupted
            drops += 1
            playersDropped = running
            resetCount += 1
            return (resetCount, resetHandlers, running && !interrupted && !playbackOnly)
        }
        NSLog("SHAFT voice: the system restarted its audio services; the engine was made anew (%d)", count)
        if resumes {
            for attempt in 0..<5 {                 // the services may need some seconds: up to 4.5 s in all
                if attempt > 0 { Thread.sleep(forTimeInterval: 0.3 * pow(2, Double(attempt - 1))) }
                do {
                    try start(telling: .reset)
                    break
                } catch {
                    NSLog("SHAFT voice: running again after a reset failed (attempt %d): %@", attempt + 1,
                          error.localizedDescription)
                }
            }
        }
        for handler in handlers { handler(count) } // after the start: what they say next has an engine to play on
        // What was said meanwhile is lost: the microphone's owner listens afresh, after the call if there is one.
        if !lock.withLock({ lossUntold }) { reportMicrophoneLost() }
    }

    /// The system interrupted the audio (a call, Siri): the engine is paused, the players keep their place.
    func interruptionBegan() {
        let paused = lock.withLock {
            guard running else { return false }
            interrupted = true
            engine.pause()
            return true
        }
        if paused { tellChange(.interruption, repaired: repairs) }
    }

    /// The interruption ended. `shouldResume`: the system says the app may play again, so the graph runs again.
    /// Otherwise it stays paused until the next `start()`.
    func interruptionEnded(shouldResume: Bool) {
        let paused = lock.withLock { running && interrupted }
        guard paused else { return }
        guard shouldResume else { reportMicrophoneLost(); return }
        restart(reason: "interruption ended", resuming: true, telling: .interruption)
    }

    /// Run the engine again after a change. An engine still running (a route change it followed) is paused and
    /// started, so the voice-processing I/O takes the new route and the players keep their place; one the system
    /// stopped is started with its players stopped and the restart handlers run (`addRestartHandler`). A start that
    /// fails is tried twice more, 0.3 s apart (a device can still be settling); then the graph stays stopped and the
    /// next `start()` tries again.
    private func restart(reason: String, resuming: Bool = false, telling why: VoiceAudioRow.Why = .restart) {
        let repaired = repairs
        for attempt in 0..<3 {
            if attempt > 0 { Thread.sleep(forTimeInterval: 0.3) }
            let outcome: Result<Bool?, any Error> = lock.withLock {
                // Stopped by its owner meanwhile, or paused by an interruption that is still on: nothing to do.
                guard running, resuming || !interrupted else { return .success(nil) }
                do {
                    if resuming || !built { try activateSession() }      // not built: a reset nothing could start after
                    // Paused by the graph (an interruption) or still running: the players' audio is kept.
                    if !resuming && !engine.isRunning && stopDroppedPlayers() { playersDropped = true }
                    if engine.isRunning { engine.pause() }
                    try buildIfNeeded()                 // a reset came during the call
                    engine.mainMixerNode.outputVolume = silent ? 0 : 1
                    refreshMicrophoneTap()
                    try startCancelling()
                    interrupted = false
                    restartCount += 1
                    return .success(takeDropped())
                } catch {
                    return .failure(error)
                }
            }
            switch outcome {
            case .success(let dropped):
                guard let dropped else { return }
                if dropped { runRestartHandlers() }
                tellChange(why, repaired: repaired)
                tellLoss()
                return
            case .failure(let error):
                NSLog("SHAFT voice: running again after a %@ failed (attempt %d): %@", reason, attempt + 1,
                      error.localizedDescription)
            }
        }
        reportMicrophoneLost()
    }

    private func reportMicrophoneLost() {
        let callback = lock.withLock {
            lossUntold = false
            return running ? microphoneLost : nil
        }
        callback?()
    }

    /// How many times the engine was made anew.
    var resets: Int { lock.withLock { resetCount } }

    /// How many times the speech player lost what it had queued: a buffer queued before one of them was not all played.
    var dropCount: Int { lock.withLock { drops } }

    /// Under `lock`, the engine stopped by the system: stop the players that still say they play (their queued audio
    /// is gone), so their owners see they must queue again. True when there was one.
    private func stopDroppedPlayers() -> Bool {
        var any = false
        for player in [speechPlayer, workingPlayer, earconPlayer]
            where player.isPlaying || (player === speechPlayer && (speechHeld || speechToResume)) {
            if player === speechPlayer { drops += 1 }
            player.stop()
            any = true
        }
        return any
    }

    /// Under `lock`, after a start that succeeded: whether the restart handlers must run, cleared.
    private func takeDropped() -> Bool {
        defer { playersDropped = false }
        return playersDropped
    }

    private func runRestartHandlers() {
        let handlers = lock.withLock { restartHandlers }
        guard !handlers.isEmpty else { return }
        changes.addOperation { for handler in handlers { handler() } }
    }

    /// Under `lock`: the microphone tap, if any, in the input's format now. A tap in a stale format stops the engine
    /// from starting, so it is installed again whenever the format moved.
    private func refreshMicrophoneTap() {
        guard !silent, let tap = microphoneTap else { return }
        let node = engine.inputNode
        let format = node.outputFormat(forBus: 0)
        if let tapFormat, tapFormat == format { return }
        node.removeTap(onBus: 0)
        node.installTap(onBus: 0, bufferSize: 4096, format: format) { [echo] buffer, when in
            tap(buffer)                            // first: what listens never waits for the measure
            echo?.hearing(buffer, at: Self.start(of: buffer, when))
        }
        tapFormat = format
    }

    /// Under `lock`. On iOS: the session's category for this graph, made active.
    private func activateSession() throws {
        #if os(iOS)
        if playbackOnly { return }
        let session = AVAudioSession.sharedInstance()
        do {
            if silent {
                try session.setCategory(.ambient, mode: .default, options: [.mixWithOthers])
            } else {
                try session.setCategory(.playAndRecord, mode: echoCancellation ? .voiceChat : .default,
                                        options: [.allowBluetoothHFP, .allowBluetoothA2DP, .defaultToSpeaker])
            }
            try session.setActive(true)
        } catch {
            throw VoiceAudioError.engineFailed("audio session: \(error.localizedDescription)")
        }
        #endif
    }

    /// Under `lock`: start the engine, and turn echo cancellation on again if it is found off.
    private func startCancelling() throws {
        try startEngine()
        try repairCancellation()
    }

    /// Under `lock`, the engine running: turn echo cancellation on again if it is off. It can be switched only while the
    /// engine is stopped, which drops what the players had: with speech still to be said it waits for its end. The engine
    /// runs afterwards as it did before, with echo cancellation or without.
    private func repairCancellation() throws {
        repairWaits = false
        guard isCancelling == false, repairAttempts < Self.repairLimit else { return }
        if cancellationForTests == nil, engine.inputNode.isVoiceProcessingEnabled {
            repairAttempts += 1
            engine.inputNode.isVoiceProcessingBypassed = false     // on but bypassed: no stop needed
        } else if speechQueued > 0 {
            repairWaits = true
            return
        } else {
            repairAttempts += 1
            if stopDroppedPlayers() { playersDropped = true }
            engine.stop()
            do {
                if let cancellationForTests {
                    cancellationForTests.turnOn()
                } else {
                    try engine.inputNode.setVoiceProcessingEnabled(true)
                    engine.inputNode.isVoiceProcessingBypassed = false
                }
                refreshMicrophoneTap()             // switching it may have moved the microphone's format
                try startEngine()
            } catch {
                NSLog("SHAFT voice: echo cancellation could not be turned on again: %@", error.localizedDescription)
                engine.stop()
                if cancellationForTests == nil { try? engine.inputNode.setVoiceProcessingEnabled(false) }
                refreshMicrophoneTap()
                try startEngine()
            }
        }
        let on = isCancelling == true
        if on { repairCount += 1 }
        NSLog("SHAFT voice: echo cancellation was off; %@ (try %d of %d)", on ? "on again" : "still off", repairAttempts,
              Self.repairLimit)
    }

    /// Queue a piece of speech, the `count`th on the player: seen running, counted and queued in one step, or a repair that
    /// waits for the speech to end could stop the engine in between. During a call it plays afterwards; `held`: when let go.
    /// The drops so far, or nil with nothing to play it on, or with `resets` out of date. `completion` comes on a thread of
    /// the system's, never in here.
    func queueSpeech(_ buffer: AVAudioPCMBuffer, count: Int, held: Bool, resets: Int,
                     completion: @escaping @Sendable () -> Void) -> Int? {
        lock.withLock {
            guard connected, resets == resetCount, running, interrupted || engine.isRunning else { return nil }
            whileQueueingForTests?()
            speechQueued = count
            speechPlayer.scheduleBuffer(buffer, completionCallbackType: .dataPlayedBack) { _ in completion() }
            if !engine.isRunning {
                if !speechHeld { speechToResume = true }
            } else if !held && !speechPlayer.isPlaying {
                speechPlayer.play()
            }
            return drops
        }
    }

    /// The speech output has this many buffers on the player. At none, a repair that waited for them runs.
    func speechQueued(_ count: Int) {
        let due = lock.withLock {
            speechQueued = count
            return count == 0 && repairWaits
        }
        if due { changes.addOperation { [weak self] in self?.repairWhatWaited() } }
    }

    /// Drop all the speech there is on the player. In one step: a repair must not stop the same player meanwhile.
    func dropSpeech() {
        let due = lock.withLock {
            speechPlayer.stop()
            speechQueued = 0
            return repairWaits
        }
        if due { changes.addOperation { [weak self] in self?.repairWhatWaited() } }
    }

    func repairWhatWaited() {
        let repaired = repairs
        do {
            let dropped = try lock.withLock {
                guard repairWaits, speechQueued == 0, running, !interrupted, engine.isRunning else { return false }
                try repairCancellation()
                return takeDropped()
            }
            if dropped { runRestartHandlers() }
            if repairs > repaired { tellChange(.repair, repaired: repaired) }
        } catch {
            NSLog("SHAFT voice: the engine did not run again after a repair: %@", error.localizedDescription)
            restart(reason: "failed repair")
        }
    }

    /// Under `lock`: whether echo cancellation is on, as the system says; nil on a graph that never has it.
    private var isCancelling: Bool? {
        if let cancellationForTests { return cancellationForTests.isOn() }
        guard echoCancellation, !silent, built else { return nil }
        return engine.inputNode.isVoiceProcessingEnabled && !engine.inputNode.isVoiceProcessingBypassed
    }

    /// Under `lock`.
    private func startEngine() throws {
        if failingStarts > 0 {
            failingStarts -= 1
            throw VoiceAudioError.engineFailed("a start made to fail (test)")
        }
        connectMixerToOutput()
        engine.prepare()
        do {
            try engine.start()
        } catch {
            throw VoiceAudioError.engineFailed(error.localizedDescription)
        }
        if speechToResume {
            speechToResume = false
            speechPlayer.play()
        }
    }

    /// The format the main mixer feeds the output in: the microphone's sample rate, the output's channels (stereo when
    /// the output tells none). Nil on a silent graph, or with no microphone to match.
    func mixerOutputFormat() -> AVAudioFormat? {
        guard !silent, !playbackOnly else { return nil }
        let rate = engine.inputNode.outputFormat(forBus: 0).sampleRate
        guard rate > 0 else { return nil }
        let channels = engine.outputNode.inputFormat(forBus: 0).channelCount
        return AVAudioFormat(standardFormatWithSampleRate: rate, channels: channels > 0 ? channels : 2)
    }

    /// Under `lock`: the main mixer feeds the output at the microphone's sample rate. Voice processing needs both sides
    /// at one rate, or the engine does not start (-10875, "client-side input and output formats do not match"). With
    /// it on, the output node tells no format of its own, so a mixer left to connect itself falls back to 44.1 kHz
    /// against a 48 kHz microphone. Done on every start, so a device that moved the rate (AirPods) is followed.
    private func connectMixerToOutput() {
        guard let format = mixerOutputFormat() else { return }
        let current = engine.mainMixerNode.outputFormat(forBus: 0)
        if current.sampleRate == format.sampleRate && current.channelCount == format.channelCount { return }
        engine.connect(engine.mainMixerNode, to: engine.outputNode, format: format)
    }

    /// Listen for what the system does to the audio: the engine's configuration changes (both platforms), and on iOS
    /// the session's interruptions and route changes.
    ///
    /// Each is only queued where it is posted: posting waits for its observers, so work done for them there (or on a queue
    /// the notification center waits for) could wait for the lock of a start that posted the change itself.
    private func observe() {
        let center = NotificationCenter.default
        func on(_ name: Notification.Name,
                _ work: @escaping @Sendable (Notification) -> (@Sendable (VoiceAudioGraph) -> Void)?) {
            observers.append(center.addObserver(forName: name, object: nil, queue: nil) { [weak self] note in
                guard let self, let change = work(note) else { return }
                changes.addOperation { [weak self] in if let self { change(self) } }
            })
        }
        on(.AVAudioEngineConfigurationChange) { note in
            guard let changed = (note.object as? AVAudioEngine).map(ObjectIdentifier.init) else { return nil }
            return { if ObjectIdentifier($0.engine) == changed { $0.configurationChanged() } }     // not one made anew since
        }
        #if os(iOS)
        on(AVAudioSession.mediaServicesWereResetNotification) { _ in { $0.mediaServicesReset() } }
        on(AVAudioSession.routeChangeNotification) { note in
            let raw = note.userInfo?[AVAudioSessionRouteChangeReasonKey] as? UInt
            let reason = raw.flatMap(AVAudioSession.RouteChangeReason.init(rawValue:))
            let deviceChanged = reason == .newDeviceAvailable || reason == .oldDeviceUnavailable
            return { $0.routeChanged(deviceChanged: deviceChanged) }
        }
        if #available(iOS 27, *) {
            on(AVAudioSession.didBecomeInactiveNotification) { note in
                let context = note.userInfo?[AVAudioSession.deactivationContextKey] as? AVAudioSession.DeactivationContext
                guard context?.source == .system else { return nil }
                return { $0.interruptionBegan() }
            }
            on(AVAudioSession.resumptionRecommendationNotification) { note in
                let context = note.userInfo?[AVAudioSession.resumptionContextKey] as? AVAudioSession.ResumptionContext
                let shouldResume = context?.recommendation == .shouldResume
                return { $0.interruptionEnded(shouldResume: shouldResume) }
            }
        } else {
            on(AVAudioSession.interruptionNotification) { note in
                let rawType = note.userInfo?[AVAudioSessionInterruptionTypeKey] as? UInt
                switch rawType.flatMap(AVAudioSession.InterruptionType.init(rawValue:)) {
                case .began:
                    return { $0.interruptionBegan() }
                case .ended:
                    let rawOptions = note.userInfo?[AVAudioSessionInterruptionOptionKey] as? UInt ?? 0
                    let shouldResume = AVAudioSession.InterruptionOptions(rawValue: rawOptions).contains(.shouldResume)
                    return { $0.interruptionEnded(shouldResume: shouldResume) }
                default:
                    return nil
                }
            }
        }
        #endif
    }
}

extension VoiceAudioGraph {
    /// The audio as it is now, for the voice log.
    func audioState() -> VoiceAudioState {
        var state = VoiceAudioState()
        let now = VoiceClock.now()
        lock.withLock {
            state.cancelling = isCancelling
            if state.cancelling != nil, cancellationForTests == nil { state.agc = engine.inputNode.isVoiceProcessingAGCEnabled }
            state.restarts = restartCount
            state.repairs = repairCount
            state.resumed_s = resumedAt.map { now - $0 }
        }
        if let echo {
            state.playing_s = echo.playingFor(at: now)
            if let reading = echo.latest(at: now) {
                state.echo_share = reading.share
                state.echo_db = reading.gain
                state.echo_lag_s = reading.lag
                state.play_db = reading.played
            }
            state.mic_mode = switch AVCaptureDevice.activeMicrophoneMode {
            case .standard: "standard"
            case .wideSpectrum: "wide_spectrum"
            case .voiceIsolation: "voice_isolation"
            @unknown default: "other"
            }
            #if os(iOS)
            state.mode = AVAudioSession.sharedInstance().mode.rawValue
            #endif
        }
        return state
    }

    /// The echo over one reply: from here to `takeEchoSpan`, nil when nothing was measured.
    func beginEchoSpan() { echo?.beginSpan(at: VoiceClock.now()) }
    func takeEchoSpan() -> EchoMeter.Span? { echo?.takeSpan() }

    /// The one-minute try (`EchoTrial`) only: the system's automatic gain (nil: leave it), and how loud this graph plays.
    /// Both are this graph's own, and go with it.
    func setTrial(automaticGain: Bool?, level: Float) {
        lock.withLock {
            guard !silent, echoCancellation, built else { return }
            if let automaticGain { engine.inputNode.isVoiceProcessingAGCEnabled = automaticGain }
            engine.mainMixerNode.outputVolume = level
        }
    }

    /// After the system stopped the engine (a device change), the working or waiting sound loops on if it was on: its
    /// player lost the loop with the engine, and VoiceTurn asks for each sound only when it starts.
    public func keepWorkingSound(_ sounds: GeneratedVoiceSounds) {
        addRestartHandler { [weak sounds] in sounds?.resumeLoops() }
    }
}

/// The microphone and speech-recognition permissions voice mode needs, read and asked for. Reading never prompts;
/// the request functions do (the app calls them when voice mode first opens, never in tests).
public enum VoicePermissions {
    public enum Status: String, Sendable, Equatable {
        case notDetermined, denied, restricted, granted
    }

    /// The microphone permission now.
    public static func microphone() -> Status {
        switch AVAudioApplication.shared.recordPermission {
        case .granted: return .granted
        case .denied: return .denied
        default: return .notDetermined
        }
    }

    /// Ask for the microphone (prompts once); true when granted.
    public static func requestMicrophone() async -> Bool {
        await AVAudioApplication.requestRecordPermission()
    }

    /// The speech-recognition permission now.
    public static func speechRecognition() -> Status {
        status(SFSpeechRecognizer.authorizationStatus())
    }

    /// Ask for speech recognition (prompts once).
    public static func requestSpeechRecognition() async -> Status {
        await withCheckedContinuation { continuation in
            SFSpeechRecognizer.requestAuthorization { continuation.resume(returning: status($0)) }
        }
    }

    private static func status(_ value: SFSpeechRecognizerAuthorizationStatus) -> Status {
        switch value {
        case .authorized: return .granted
        case .denied: return .denied
        case .restricted: return .restricted
        default: return .notDetermined
        }
    }
}

/// The speaking voices installed on this device, as reported to the server (§17) for the instance to choose from:
/// English and Italian only, novelty voices (Bells, Zarvox…) left out since nobody holds a conversation in them.
public enum InstalledVoices {
    /// Read off the main thread. On iOS 27 `speechVoices()` waits for the main thread (an accessibility forced sync), so
    /// asked from it the app froze for good right after pairing, the launch voice report holding it (2026-11-30, iPad
    /// simulator).
    public static func report() async -> [VoicesResponse.AvailableVoice] {
        await Task.detached(priority: .utility) { reportHere() }.value
    }

    /// On the calling thread: never the main one.
    static func reportHere() -> [VoicesResponse.AvailableVoice] {
        AVSpeechSynthesisVoice.speechVoices()
            .filter { isReported($0.language) && !$0.voiceTraits.contains(.isNoveltyVoice) }
            .map {
                VoicesResponse.AvailableVoice(identifier: $0.identifier, name: $0.name, language: $0.language,
                                              quality: quality($0.quality))
            }
            .sorted { ($0.language, $0.name, $0.identifier) < ($1.language, $1.name, $1.identifier) }
    }

    /// en-* and it-* (BCP 47 tags as AVSpeechSynthesisVoice gives them).
    static func isReported(_ language: String) -> Bool {
        let lower = language.lowercased()
        return lower == "en" || lower == "it" || lower.hasPrefix("en-") || lower.hasPrefix("it-")
    }

    static func quality(_ quality: AVSpeechSynthesisVoiceQuality) -> String {
        switch quality {
        case .premium: return "premium"
        case .enhanced: return "enhanced"
        default: return "default"
        }
    }
}
