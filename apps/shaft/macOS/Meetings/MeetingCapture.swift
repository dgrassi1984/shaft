import AudioToolbox
import CoreAudio
import Foundation
import SHAFTKit
import os
import Synchronization

private let logger = Logger(subsystem: "io.github.dgrassi1984.shaft", category: "meetings")
fileprivate func log(_ s: String) { logger.info("\(s, privacy: .public)") }

fileprivate func check(_ status: OSStatus, _ what: String) throws {
    if status != noErr { throw NSError(domain: "MeetingCapture", code: Int(status), userInfo: [NSLocalizedDescriptionKey: "\(what) failed: OSStatus \(status)"]) }
}

fileprivate func hostSeconds(_ host: UInt64) -> Double { Double(AudioConvertHostTimeToNanos(host)) / 1e9 }

fileprivate func iso(_ d: Date) -> String { ISO8601DateFormatter().string(from: d) }


/// A stretch of the recording with no captured audio, filled with silence so the timeline stays aligned.
/// A stretch of the recording with no captured audio: up to a minute is filled with silence so the timeline stays
/// aligned; a longer one (the lid closed) is not, and `wallSeconds` says how long it lasted, as the iPhone's do.
struct MeetingGap: Codable, Sendable, Equatable { var start: Double; var end: Double; var reason: String; var wallSeconds: Double? = nil }

/// Interleaved float frames from the IO thread (the one producer) to the control queue (the one consumer), which writes
/// them to the file. The IO thread never waits on the disk; the control queue writes four times a second, so a crash
/// or a kill loses at most that much (bug 2026-11-30: `ExtAudioFileWriteAsync` held its whole 70 s buffer in memory
/// before writing any of it, and a SHAFT ended by macOS lost the last minute of a meeting, a short one all of it).
final class MeetingFrameRing: @unchecked Sendable {
    let capacity: Int
    let channels: Int
    private let storage: UnsafeMutablePointer<Float>
    private let head = Atomic<Int>(0)          // frames pushed since the start
    private let tail = Atomic<Int>(0)          // frames handed to the writer since the start

    init(frames: Int, channels: Int) {
        capacity = max(frames, 1)
        self.channels = channels
        storage = .allocate(capacity: capacity * channels)
        storage.initialize(repeating: 0, count: capacity * channels)
    }

    deinit { storage.deallocate() }

    /// Frames waiting for the writer.
    var count: Int { head.load(ordering: .acquiring) - tail.load(ordering: .acquiring) }

    /// Copies up to `frames` frames in; returns how many fit (the rest is the caller's to count as lost).
    func push(_ source: UnsafePointer<Float>, frames: Int) -> Int {
        let h = head.load(ordering: .relaxed)
        let n = min(frames, capacity - (h - tail.load(ordering: .acquiring)))
        guard n > 0 else { return 0 }
        let start = h % capacity, first = min(n, capacity - start)
        (storage + start * channels).update(from: source, count: first * channels)
        if n > first { storage.update(from: source + first * channels, count: (n - first) * channels) }
        head.store(h + n, ordering: .releasing)
        return n
    }

    /// Hands the waiting frames to `body`, oldest first, in at most two contiguous runs, then frees them; the count.
    @discardableResult
    func drain(_ body: (UnsafeMutablePointer<Float>, Int) -> Void) -> Int {
        let t = tail.load(ordering: .relaxed)
        let h = head.load(ordering: .acquiring)
        let n = h - t
        guard n > 0 else { return 0 }
        let start = t % capacity, first = min(n, capacity - start)
        body(storage + start * channels, first)
        if n > first { body(storage, n - first) }
        tail.store(h, ordering: .releasing)
        return n
    }
}

/// The Mac's meeting capture (docs/meetings.md): the microphone and, online, every other process's audio through a Core
/// Audio process tap, in one private aggregate device (the mic is the clock, the tap drift-compensated), written as one
/// IMA4 CAF file (it survives the app quitting or crashing mid-recording, as the iPhone's does) — channel 1 the mic,
/// channel 2 the system audio. The IO thread queues frames in a `MeetingFrameRing`; the control queue writes them
/// every quarter second. The microphone can change while it records: the new input runs beside the old one until it
/// sends audio (`MeetingInputs.candidates` says which it should be). A watchdog rebuilds tap + aggregate when callbacks stop or
/// the tap turns to digital silence while the mic hears speech, and fills each stretch without audio with silence,
/// recorded as a gap. Ported from the measured spike recorder; the IO thread and the control queue share state only
/// through atomics, hence @unchecked Sendable.
final class MeetingCapture: @unchecked Sendable {
    let online: Bool
    let url: URL
    let stallSeconds: Double
    /// The microphone chosen for this recording, by UID, or nil for the system default input, which is then followed when
    /// it changes. Control queue once started.
    private(set) var chosenUID: String?
    /// The last choice that was carried out: a refused one goes back to it, never to another still being tried.
    private var committedUID: String?
    let system: any MeetingAudioSystem
    let control = DispatchQueue(label: "shaft.meeting.control")
    let io = DispatchQueue(label: "shaft.meeting.io", qos: .userInteractive)
    private var timer: DispatchSourceTimer?
    private var writer: DispatchSourceTimer?
    /// The frames on their way to the file (sized at the start, from the file's rate).
    private(set) var ring: MeetingFrameRing?
    static let systemAudioWarningCause = "tap"
    /// A live problem by cause ("write", "tap", "mic", "device"), or nil when that cause has cleared: the recorder
    /// shows the ones still standing (review 2026-11-27: a recovered device still said "Recording is paused").
    var onWarning: (@Sendable (String, String?) -> Void)?
    /// The microphone in use changed, or a choice was refused (control queue).
    var onInput: (@Sendable (MeetingInputChange) -> Void)?

    var file: ExtAudioFileRef?
    /// The device's rate now. It changes with the microphone, and with AirPods switching to call mode: set by either
    /// thread, read by both.
    var sampleRate: Double {
        get { Double(bitPattern: rateBits.load(ordering: .relaxed)) }
        set { rateBits.store(newValue.bitPattern, ordering: .relaxed) }
    }
    private let rateBits = Atomic<UInt64>((48_000.0).bitPattern)
    /// The file's rate, fixed at the start; ExtAudioFile converts a later device rate to it.
    var fileRate: Double = 48_000
    var channels: UInt32 { online ? 2 : 1 }
    /// The input being recorded, and the one being brought up beside it: it takes over once it sends audio, so a change
    /// of microphone loses none (`route`). Control queue.
    private(set) var live: MeetingSource?
    private(set) var pending: (source: MeetingSource, cause: MeetingInputChange.Cause, since: UInt64,
                                 wanted: String?)?
    /// Which input's callbacks are recorded: the live one's generation in the high half, the pending one's in the low
    /// (0: none). One word, so a takeover on the IO thread and a cancel on the control queue cannot both win.
    private let route = Atomic<UInt64>(0)
    private var generation: UInt32 = 0
    /// False between a stopped input and the next one started: `live` is then only the last one used.
    private(set) var running = false
    /// Where in the file the last takeover happened (IO thread writes, `settleSwitch` reads).
    private let takeoverFrame = Atomic<Int>(0)
    /// Inputs that would not start, skipped until the devices or the choice change.
    private var refused: Set<String> = []
    private var startsWithoutAudio = 0
    private var inputsSeen: MeetingInputs?
    private var outputChanged = false
    private var changeCount = 0
    private var stopped = false
    private var finished: [String: Any]?
    /// Every microphone this recording used, for the sidecar.
    private(set) var inputsUsed: [[String: Any]] = []
    var inputName: String { live?.microphone.name ?? "?" }
    var started = Date()
    /// Added to from both threads.
    var gaps: [MeetingGap] { gapList.withLock { $0 } }
    private let gapList = Mutex<[MeetingGap]>([])
    var rebuilds: [[String: String]] = []
    var stallThreshold: Double
    var noCallbackGrace: Double = 2              // doubles on each rebuild that brings no callbacks, back to 2 on audio
    var warnedSilentTap = false
    var warnedWriteFailed = false
    var warnedSilentMic = false
    var warnedPaused = false
    private var ticks = 0

    // Written by the IO thread, read by the watchdog.
    let lastCallback = Atomic<UInt64>(0)        // mach host time of the last IOProc call, or of the last (re)start
    let lastAudio = Atomic<UInt64>(0)           // mach host time of the last IOProc call that wrote audio
    /// mach_continuous_time() of the last audio written: it also runs while the Mac sleeps, so a closed lid shows as
    /// a gap (review 2026-11-27: host time stops in sleep, and the hour asleep vanished from the timeline).
    let lastAudioWall = Atomic<UInt64>(0)
    let tapEverHeard = Atomic<Bool>(false)      // any non-zero system-audio sample since the start
    /// Frames queued for the file: the position in the recording's timeline that gaps are placed at.
    let framesQueued = Atomic<Int>(0)
    /// Frames the file took (written by the control queue).
    let framesWritten = Atomic<Int>(0)
    /// Frames that never reached the file (the queue full, or the file refused them): reported in the sidecar and to
    /// the operator, never counted as recorded (review 2026-11-25: a refused write still counted, so a short file had a
    /// full-length sidecar).
    let framesLost = Atomic<Int>(0)
    let lastWriteError = Atomic<Int32>(0)
    let tapSilentFrames = Atomic<Int>(0)        // consecutive frames of exact-zero tap audio
    /// Consecutive frames where the mic sent digital silence (under −90 dBFS). A working microphone in a quiet room
    /// never does for long, also when nobody speaks.
    let micSilentFrames = Atomic<Int>(0)
    /// Milliseconds awake with no audio, in stretches over `unrecordedLeast`: told at the stop.
    let unrecorded = Atomic<Int>(0)
    /// The microphone's RMS in the last callback, as Float bits, for the meter.
    let micLevel = Atomic<UInt32>(0)
    /// The system audio's (tap) RMS in the last callback, as Float bits, for the meter; 0 in person.
    let systemLevel = Atomic<UInt32>(0)
    let micLoudWhileSilent = Atomic<Int>(0)     // frames in that stretch where the mic was above −50 dBFS
    // IO-thread-only state.
    var pendingGapReason = ""                    // set by a rebuild: why the next gap happened
    let scratch = UnsafeMutablePointer<Float>.allocate(capacity: 2 * 65_536)
    /// The file-rate frames when the device runs at another rate (resampled here: the writer's client format stays
    /// the file's, never changed mid-file), and silence for gaps.
    let resampled = UnsafeMutablePointer<Float>.allocate(capacity: 2 * 65_536 * 8)
    let silence = UnsafeMutablePointer<Float>.allocate(capacity: 2 * 32_768)
    var resamplePosition = 0.0                   // in input frames, from the first frame of the next callback
    var resamplePrevious: (Float, Float) = (0, 0)
    /// What the pending input has sent so far.
    private var arriving: (generation: UInt32, since: UInt64, mic: Bool, tap: Bool) = (0, 0, false, false)
    private var recordedEnd = 0.0                // host seconds, by the input's own time stamps, where its audio ends
    private let pendingRate = Atomic<UInt64>(0)  // bits of the rate the pending input runs at now (control writes)
    private var tapRestarts = 0                  // restarts beside itself refused since the output changed (control)
    private var choiceName: String?              // of the last choice, for one that is not connected (control)
    /// Why the last choice is not in use, until another is. While paused it does not say what is recorded: it is said
    /// again, with that, when audio arrives (control).
    private var refusal: String? {
        didSet {
            guard refusal != nil || oldValue != nil else { return }
            onWarning?("switch", refusal.map { $0 + (warnedPaused ? "" : " The recording goes on from \"\(inputName)\".") })
        }
    }
    private var choiceWaits = false              // a choice made while no input could start (control)
    private var joinAt = 0.0                     // after a takeover: where the old input's audio ended, until joined
    private var trimLeft = 0                     // frames of the new input still to leave out

    init(online: Bool, url: URL, stallSeconds: Double, inputUID: String? = nil,
         system: any MeetingAudioSystem = CoreAudioMeetingSystem()) {
        self.online = online
        self.url = url
        self.stallSeconds = stallSeconds
        chosenUID = inputUID
        committedUID = inputUID
        self.system = system
        self.stallThreshold = stallSeconds
        silence.initialize(repeating: 0, count: 2 * 32_768)
    }

    deinit {
        scratch.deallocate()
        resampled.deallocate()
        silence.deallocate()
    }      // here, not in stop(): a start that throws never reaches stop()

    func start() throws {
        // The microphones are looked up here, at the start, not only when the menu was read, and one that will not start
        // leaves its place to the next.
        let inputs = system.inputs()
        inputsSeen = inputs
        var failure: (any Error)?
        for microphone in inputs.candidates(chosen: chosenUID) where !running {
            do { try begin(microphone) } catch {
                log("\(microphone.name) did not start: \(error.localizedDescription)")
                failure = failure ?? error
            }
        }
        guard running, let source = live else {
            try? FileManager.default.removeItem(at: url)
            try? FileManager.default.removeItem(at: url.deletingPathExtension().appendingPathExtension("json"))
            throw failure ?? Self.noMicrophone
        }
        let timer = DispatchSource.makeTimerSource(queue: control)
        timer.schedule(deadline: .now() + 1, repeating: 1)
        timer.setEventHandler { [weak self] in self?.tick() }
        timer.resume()
        self.timer = timer
        startWriter()
        log("recording \(online ? "online (mic + system)" : "in person (mic)") at \(Int(sampleRate)) Hz from \"\(inputName)\"; input buffers \(source.bufferChannels), mic buffers \(source.micBuffers)")
    }

    /// Opens the file at this microphone's rate and starts recording from it; undone when it will not start.
    private func begin(_ microphone: MeetingMicrophone) throws {
        let source = try open(microphone)
        do {
            live = source
            sampleRate = source.rate
            try openWriter()
            started = Date()
            lastAudio.store(mach_absolute_time(), ordering: .relaxed)    // the clock starts at the start
            lastAudioWall.store(mach_continuous_time(), ordering: .relaxed)
            pendingGapReason = "device start"
            writeStartSidecar()
            used(source, at: 0, cause: nil)
            try startLive(source)
        } catch {
            system.close(source)
            live = nil
            inputsUsed = []
            if let file { ExtAudioFileDispose(file) }
            file = nil
            throw error
        }
    }

    private static let noMicrophone = NSError(domain: "MeetingCapture", code: 3, userInfo: [NSLocalizedDescriptionKey:
        "no microphone is connected"])

    /// How often the control queue writes the queued frames to the file: about this much is lost to a kill (more
    /// only while a rebuild holds the control queue).
    static let writeInterval: DispatchTimeInterval = .milliseconds(250)

    /// Writes the queued frames every `writeInterval` until the stop.
    func startWriter() {
        let writer = DispatchSource.makeTimerSource(queue: control)
        writer.schedule(deadline: .now() + Self.writeInterval, repeating: Self.writeInterval)
        writer.setEventHandler { [weak self] in
            self?.settleSwitch()
            self?.followPendingRate()
            self?.drain()
        }
        writer.resume()
        self.writer = writer
    }

    /// Opens the file at the device's rate now, and the queue that feeds it. IMA4 in a CAF: an hour of two channels at
    /// 48 kHz is ~170 MB instead of 1.4 GB of float PCM, and a file cut short by a quit or a crash still opens
    /// (MeetingFiles.trimPartialPacket), where an .m4a has no index.
    func openWriter() throws {
        fileRate = sampleRate
        var fmt = clientFormat(sampleRate)
        file = try openFile(fmt: &fmt)
        // Room for a gap's silence queued in one go (up to maxGapFill) on top of live audio, and for the control queue
        // being held up by a rebuild (~35 MB at 48 kHz, two channels).
        ring = MeetingFrameRing(frames: Int((Self.maxGapFill + 30) * fileRate), channels: Int(channels))
    }

    /// Creates the IMA4 CAF file at `fileRate` and sets the client format (float PCM at the device's rate). IMA4 has a
    /// fixed packet size and no bit-rate setting, so the 24 kHz AirPods case (bug 2026-11-27: an AAC bit rate refused,
    /// a 28-byte file) cannot recur.
    func openFile(fmt: inout AudioStreamBasicDescription) throws -> ExtAudioFileRef {
        var ima = AudioStreamBasicDescription(mSampleRate: fileRate, mFormatID: kAudioFormatAppleIMA4, mFormatFlags: 0,
                                              mBytesPerPacket: 34 * channels, mFramesPerPacket: 64, mBytesPerFrame: 0,
                                              mChannelsPerFrame: channels, mBitsPerChannel: 0, mReserved: 0)
        var created: ExtAudioFileRef?
        try check(ExtAudioFileCreateWithURL(url as CFURL, kAudioFileCAFType, &ima, nil, AudioFileFlags.eraseFile.rawValue, &created), "create file")
        guard let f = created else { throw NSError(domain: "MeetingCapture", code: 2, userInfo: [NSLocalizedDescriptionKey: "create file returned no file"]) }
        do {
            try check(ExtAudioFileSetProperty(f, kExtAudioFileProperty_ClientDataFormat, UInt32(MemoryLayout<AudioStreamBasicDescription>.size), &fmt), "client format")
        } catch { ExtAudioFileDispose(f); throw error }
        return f
    }

    /// The float PCM format the IO thread hands the writer at `rate`.
    func clientFormat(_ rate: Double) -> AudioStreamBasicDescription {
        AudioStreamBasicDescription(mSampleRate: rate, mFormatID: kAudioFormatLinearPCM,
                                    mFormatFlags: kAudioFormatFlagIsFloat | kAudioFormatFlagIsPacked,
                                    mBytesPerPacket: 4 * channels, mFramesPerPacket: 1, mBytesPerFrame: 4 * channels,
                                    mChannelsPerFrame: channels, mBitsPerChannel: 32, mReserved: 0)
    }

    /// Gaps up to this long are filled with silence; longer ones are only marked, with their length.
    static let maxGapFill: Double = 60

    private func open(_ microphone: MeetingMicrophone) throws -> MeetingSource {
        generation += 1
        return try system.open(microphone, online: online, generation: generation)
    }

    /// Starts `source` as the one recorded from its first callback.
    private func startLive(_ source: MeetingSource) throws {
        route.store(UInt64(source.generation) << 32, ordering: .releasing)
        lastCallback.store(mach_absolute_time(), ordering: .relaxed)
        do { try startIO(source) } catch {
            route.store(0, ordering: .releasing)
            throw error
        }
        running = true
    }

    private func startIO(_ source: MeetingSource) throws {
        try system.start(source, on: io) { [weak self] input, time in self?.onAudio(input, time, from: source) }
    }

    /// Stops every input: nothing they still send is recorded.
    private func closeAll() {
        route.store(0, ordering: .releasing)
        if let pending { system.close(pending.source) }
        pending = nil
        if let live { system.close(live) }
        running = false
    }

    // MARK: IO thread

    func onAudio(_ input: UnsafePointer<AudioBufferList>, _ time: UnsafePointer<AudioTimeStamp>, from source: MeetingSource) {
        let list = UnsafeMutableAudioBufferListPointer(UnsafeMutablePointer(mutating: input))
        guard list.count > 0, list[0].mNumberChannels > 0 else { return }
        let frames = Int(list[0].mDataByteSize) / (4 * Int(list[0].mNumberChannels))
        guard frames > 0, frames <= 65_536 else { return }
        let now = mach_absolute_time()           // when it arrived: what the watchdog and the gaps go by
        let host = time.pointee.mFlags.contains(.hostTimeValid) ? time.pointee.mHostTime : mach_absolute_time()
        guard isRecorded(source, list, frames: frames) else { return }
        let micBuffers = source.micBuffers
        let sampleRate = self.sampleRate
        // Time with no audio since the last callback (a rebuild, a stall, the Mac asleep) becomes a gap.
        let wall = mach_continuous_time()
        let missing = hostSeconds(wall) - hostSeconds(lastAudioWall.load(ordering: .relaxed)) - Double(frames) / sampleRate
        if missing > 0.5 { (joinAt, trimLeft) = (0, 0) }        // nothing left to join to
        let skip = joinUp(hostSeconds(host), frames: frames, rate: sampleRate)
        guard skip < frames else {
            lastCallback.store(now, ordering: .relaxed)
            lastAudio.store(now, ordering: .relaxed)
            lastAudioWall.store(wall, ordering: .relaxed)
            return
        }

        if missing > 0.5 {
            countUnrecorded(until: now, less: Double(frames) / sampleRate)
            fillGap(seconds: missing, reason: pendingGapReason.isEmpty ? "no audio (the Mac asleep, or a stall)" : pendingGapReason)
        }
        pendingGapReason = ""

        let ch = Int(channels)
        var micSq: Float = 0
        var sysSq: Float = 0
        var tapMax: Float = 0
        for i in skip..<frames {
            var mic: Float = 0, micN = 0, sys: Float = 0, sysN = 0
            for (b, buf) in list.enumerated() {
                guard let data = buf.mData?.assumingMemoryBound(to: Float.self) else { continue }
                let n = Int(buf.mNumberChannels)
                for c in 0..<n {
                    let v = data[i * n + c]
                    if b < micBuffers { mic += v; micN += 1 } else { sys += v; sysN += 1 }
                }
            }
            mic = micN > 0 ? mic / Float(micN) : 0
            sys = sysN > 0 ? sys / Float(sysN) : 0
            micSq += mic * mic
            sysSq += sys * sys
            tapMax = max(tapMax, abs(sys))
            scratch[(i - skip) * ch] = mic
            if ch == 2 { scratch[(i - skip) * ch + 1] = sys }
        }
        recordedEnd = hostSeconds(host) + Double(frames) / sampleRate
        let kept = frames - skip
        if sampleRate == fileRate {
            write(scratch, frames: kept)
        } else {
            write(resampled, frames: resample(kept, from: sampleRate))
        }
        lastCallback.store(now, ordering: .relaxed)
        lastAudio.store(now, ordering: .relaxed)
        lastAudioWall.store(wall, ordering: .relaxed)
        if tapMax > 0 { tapEverHeard.store(true, ordering: .relaxed) }

        micLevel.store((micSq / Float(kept)).squareRoot().bitPattern, ordering: .relaxed)
        if (micSq / Float(kept)).squareRoot() < Self.digitalSilence {
            micSilentFrames.add(kept, ordering: .relaxed)
        } else {
            micSilentFrames.store(0, ordering: .relaxed)
        }
        if online {
            systemLevel.store((sysSq / Float(kept)).squareRoot().bitPattern, ordering: .relaxed)
            if tapMax == 0 {
                tapSilentFrames.add(kept, ordering: .relaxed)
                if (micSq / Float(kept)).squareRoot() > 0.003 { micLoudWhileSilent.add(kept, ordering: .relaxed) }
            } else {
                tapSilentFrames.store(0, ordering: .relaxed)
                micLoudWhileSilent.store(0, ordering: .relaxed)
            }
        }
    }

    /// −90 dBFS, as RMS.
    static let digitalSilence: Float = 0.0000316

    /// True when this callback's audio belongs in the recording: it is the live input's, or the pending one's and it takes
    /// over now. It takes over once its microphone, and online its system audio, have sent more than zeros (a Bluetooth
    /// microphone's first second is silent). Where the live input is silent too, that is no reason to wait; where it is
    /// working it is never given up for one that sends nothing. At once when the live input has stopped.
    private func isRecorded(_ source: MeetingSource, _ list: UnsafeMutableAudioBufferListPointer, frames: Int) -> Bool {
        let now = route.load(ordering: .acquiring)
        if UInt32(now >> 32) == source.generation { return true }
        guard UInt32(truncatingIfNeeded: now) == source.generation else { return false }
        let clock = mach_absolute_time()
        if arriving.generation != source.generation { arriving = (source.generation, clock, false, false) }
        for (b, buffer) in list.enumerated() {
            guard let data = buffer.mData?.assumingMemoryBound(to: Float.self) else { continue }
            let samples = 0..<frames * Int(buffer.mNumberChannels)
            if b < source.micBuffers {
                if samples.contains(where: { abs(data[$0]) > Self.digitalSilence }) { arriving.mic = true }
            } else if samples.contains(where: { data[$0] != 0 }) { arriving.tap = true }
        }
        let waited = hostSeconds(clock) - hostSeconds(arriving.since) > Self.settleSeconds
        let stalled = hostSeconds(clock) - hostSeconds(lastCallback.load(ordering: .relaxed)) > 0.5
        let second = Int(sampleRate)            // of silence: one empty buffer in a pause says nothing
        let mic = arriving.mic || (waited && micSilentFrames.load(ordering: .relaxed) > second)
        let tap = !online || arriving.tap || tapSilentFrames.load(ordering: .relaxed) > second
        guard stalled || (mic && tap) else { return false }
        let rate = Double(bitPattern: pendingRate.load(ordering: .relaxed))     // before the exchange: still this input's
        takeoverFrame.store(framesQueued.load(ordering: .relaxed), ordering: .relaxed)       // before the exchange publishes it
        guard route.compareExchange(expected: now, desired: UInt64(source.generation) << 32,
                                    ordering: .acquiringAndReleasing).exchanged else { return false }
        sampleRate = rate
        resamplePosition = 0
        resamplePrevious = (0, 0)
        joinAt = stalled ? 0 : recordedEnd
        trimLeft = 0
        pendingGapReason = "the microphone changed"
        micSilentFrames.store(0, ordering: .relaxed)
        tapSilentFrames.store(0, ordering: .relaxed)
        micLoudWhileSilent.store(0, ordering: .relaxed)
        return true
    }

    /// Joins a new input's first audio to the old one's last, by the time each says it was heard: the frames to leave out
    /// because the old input recorded that moment already (perhaps over several callbacks); a short hole is filled with
    /// silence. Measured once. Time stamps half a second apart are two devices' different delays, not a moment heard twice.
    private func joinUp(_ start: Double, frames: Int, rate: Double) -> Int {
        if joinAt > 0 {
            let overlap = joinAt - start
            joinAt = 0
            if overlap > 0, overlap < 0.5 { trimLeft = Int((overlap * rate).rounded()) }
            if overlap < 0, overlap > -0.5 { write(silence, frames: min(Int(-overlap * fileRate), 32_768)) }
        }
        let skip = min(trimLeft, frames)
        trimLeft -= skip
        return skip
    }

    static let settleSeconds = 2.0
    static let unrecordedLeast = 5.0

    /// Time awake without audio since the last written, when long enough to be told. Host time stops while the Mac
    /// sleeps: a closed lid is no fault of the microphone's.
    private func countUnrecorded(until now: UInt64, less heard: Double = 0) {
        let seconds = hostSeconds(now) - hostSeconds(lastAudio.load(ordering: .relaxed)) - heard
        if seconds > Self.unrecordedLeast { unrecorded.add(Int(seconds * 1000), ordering: .relaxed) }
    }

    /// `frames` file-rate frames from `buffer` queued for the file (IO thread; it never waits on the disk). Frames
    /// the queue has no room for are lost, and counted.
    func write(_ buffer: UnsafeMutablePointer<Float>, frames: Int) {
        guard file != nil, let ring, frames > 0 else { return }
        let queued = ring.push(buffer, frames: frames)
        framesQueued.add(queued, ordering: .relaxed)
        if queued < frames {
            lastWriteError.store(Self.queueFull, ordering: .relaxed)    // before the count: the watchdog reads both
            framesLost.add(frames - queued, ordering: .releasing)
        }
    }

    /// The error a full queue reports (the writer fell more than a minute behind).
    static let queueFull = OSStatus(kExtAudioFileError_AsyncWriteBufferOverflow)

    /// Writes the queued frames to the file (control queue). The file takes them synchronously: once this returns
    /// they are in the file, and a kill keeps them.
    func drain() {
        guard let f = file, let ring else { return }
        ring.drain { start, frames in
            var done = 0
            while done < frames {
                let n = min(frames - done, 32_768)
                var abl = AudioBufferList(mNumberBuffers: 1, mBuffers: AudioBuffer(mNumberChannels: channels,
                                          mDataByteSize: UInt32(n * Int(channels) * 4), mData: start + done * Int(channels)))
                let status = ExtAudioFileWrite(f, UInt32(n), &abl)
                if status == noErr {
                    framesWritten.add(n, ordering: .relaxed)
                } else {
                    lastWriteError.store(status, ordering: .relaxed)
                    framesLost.add(n, ordering: .releasing)
                }
                done += n
            }
        }
    }

    /// Linear resampling of this callback's `frames` device-rate frames in `scratch` to the file's rate, in
    /// `resampled`, carrying the position and the last frame across callbacks. Speech needs no better filter.
    func resample(_ frames: Int, from rate: Double) -> Int {
        let step = rate / fileRate                    // input frames per output frame
        let ch = Int(channels)
        var out = 0
        var position = resamplePosition
        while position < Double(frames - 1) || (position < Double(frames) && frames == 1) {
            let index = Int(position.rounded(.down))
            let fraction = Float(position - Double(index))
            for c in 0..<ch {
                let a = index >= 0 ? scratch[index * ch + c] : (c == 0 ? resamplePrevious.0 : resamplePrevious.1)
                let b = scratch[min(index + 1, frames - 1) * ch + c]
                resampled[out * ch + c] = a + (b - a) * fraction
            }
            out += 1
            position += step
            if out >= 65_536 * 8 { break }
        }
        resamplePosition = position - Double(frames)
        resamplePrevious = (scratch[(frames - 1) * ch], ch == 2 ? scratch[(frames - 1) * ch + 1] : 0)
        return out
    }

    /// A stretch without audio: up to `maxGapFill` is filled with silence, so the timeline stays aligned; a longer
    /// one (the lid closed) is not filled, and its gap says how long it lasted (review 2026-11-27: filling hours in
    /// one callback stalled the capture, and a cap shifted everything after it, unsaid).
    func fillGap(seconds: Double, reason: String) {
        if seconds <= Self.maxGapFill {
            writeSilence(seconds: seconds, reason: reason)
        } else {
            let at = Double(framesQueued.load(ordering: .relaxed)) / fileRate
            record(MeetingGap(start: at, end: at, reason: reason, wallSeconds: seconds))
        }
    }

    func writeSilence(seconds: Double, reason: String) {
        guard seconds > 0.005 else { return }
        let start = Double(framesQueued.load(ordering: .relaxed)) / fileRate
        var left = Int(seconds * fileRate)
        while left > 0 {
            let n = min(left, 32_768)            // `silence` holds 32,768 frames of two channels
            write(silence, frames: n)
            left -= n
        }
        record(MeetingGap(start: start, end: Double(framesQueued.load(ordering: .relaxed)) / fileRate, reason: reason))
    }

    private func record(_ gap: MeetingGap) { gapList.withLock { $0.append(gap) } }

    /// The sidecar at the start: what a recording cut short by a crash is recovered with (review 2026-11-27: a
    /// recovered in-person recording was taken for online, and the server asked its one channel for two).
    func writeStartSidecar() {
        let fields: [String: Any] = ["started": iso(started), "mode": online ? "online" : "inperson",
                                     "channels": Int(channels), "sample_rate": fileRate, "input_device": inputName]
        if let data = try? JSONSerialization.data(withJSONObject: fields, options: [.prettyPrinted, .sortedKeys]) {
            try? data.write(to: url.deletingPathExtension().appendingPathExtension("json"))
        }
    }

    /// True when `file` can be sent: its sidecar says it ended, or it was cut short and still holds audio (then the
    /// sidecar is written from the file, saying so). False for a file with no readable audio.
    static func recover(_ file: URL) -> Bool {
        if isUploaded(file) { return true }      // the server has it: the uploader confirms, never sends it again
        let side = file.deletingPathExtension().appendingPathExtension("json")
        var fields = ((try? Data(contentsOf: side)).flatMap { try? JSONSerialization.jsonObject(with: $0) }) as? [String: Any] ?? [:]
        if fields["ended"] != nil { return (secondsInFile(file) ?? 0) > 0 }
        try? MeetingFiles.trimPartialPacket(of: file)
        guard let seconds = secondsInFile(file), seconds > 0 else { return false }
        let created = (try? file.resourceValues(forKeys: [.creationDateKey]))?.creationDate ?? Date()
        let iso = ISO8601DateFormatter()
        let started = (fields["started"] as? String).flatMap(iso.date(from:)) ?? created
        fields["started"] = iso.string(from: started)
        fields["ended"] = iso.string(from: started.addingTimeInterval(seconds))
        fields["seconds"] = seconds
        // The start sidecar says the mode; an older file's channel count does (one channel: in person).
        fields["mode"] = fields["mode"] ?? (channelsInFile(file) == 1 ? "inperson" : "online")
        fields["problems"] = ((fields["problems"] as? [String]) ?? [])
            + [String(format: "SHAFT stopped before the recording ended: %.0f s were recovered", seconds)]
        if let data = try? JSONSerialization.data(withJSONObject: fields, options: [.prettyPrinted, .sortedKeys]) {
            try? data.write(to: side)
        }
        return true
    }

    /// A file whose upload the server confirmed (its upload record has `finishedAt`): kept 7 days as insurance.
    private static func isUploaded(_ file: URL) -> Bool {
        guard let data = try? Data(contentsOf: file.appendingPathExtension("shaft-upload")),
              let record = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return false }
        return record["finishedAt"] != nil && !(record["finishedAt"] is NSNull)
    }

    static func channelsInFile(_ url: URL) -> Int? {
        var ref: ExtAudioFileRef?
        guard ExtAudioFileOpenURL(url as CFURL, &ref) == noErr, let ref else { return nil }
        defer { ExtAudioFileDispose(ref) }
        var format = AudioStreamBasicDescription()
        var size = UInt32(MemoryLayout<AudioStreamBasicDescription>.size)
        guard ExtAudioFileGetProperty(ref, kExtAudioFileProperty_FileDataFormat, &size, &format) == noErr else { return nil }
        return Int(format.mChannelsPerFrame)
    }

    /// Seconds of audio a finished file holds, or nil when it cannot be opened as audio (no moov atom).
    static func secondsInFile(_ url: URL) -> Double? {
        var ref: ExtAudioFileRef?
        guard ExtAudioFileOpenURL(url as CFURL, &ref) == noErr, let ref else { return nil }
        defer { ExtAudioFileDispose(ref) }
        var frames: Int64 = 0
        var format = AudioStreamBasicDescription()
        var size = UInt32(MemoryLayout<Int64>.size)
        guard ExtAudioFileGetProperty(ref, kExtAudioFileProperty_FileLengthFrames, &size, &frames) == noErr else { return nil }
        size = UInt32(MemoryLayout<AudioStreamBasicDescription>.size)
        guard ExtAudioFileGetProperty(ref, kExtAudioFileProperty_FileDataFormat, &size, &format) == noErr,
              format.mSampleRate > 0 else { return nil }
        return Double(frames) / format.mSampleRate
    }

    // MARK: watchdog (control queue)

    func tick() {
        // Said while the meeting is still going on, not at the stop (bug 2026-11-27: every write was refused for
        // 17 minutes and the operator learnt it only from the failed transcript). Checked first, so no other branch
        // of the watchdog can skip it.
        if !warnedWriteFailed, framesLost.load(ordering: .acquiring) > 0 {
            warnedWriteFailed = true
            onWarning?("write", "Audio is not being saved (OSStatus \(lastWriteError.load(ordering: .relaxed))). Stop and start "
                       + "the recording again, or record from the iPhone.")
        }
        settleSwitch()
        let now = mach_absolute_time()
        // What counts is audio, not an input that started: one can start again and again and send nothing.
        let sinceAudio = hostSeconds(now) - hostSeconds(lastAudio.load(ordering: .relaxed))
        if warnedPaused, running, sinceAudio < 1 {     // not the last audio of an input since closed
            warnedPaused = false
            onWarning?("device", nil)
            if let said = refusal { refusal = said }
        } else if sinceAudio > 10 {
            warnPaused("no microphone is sending audio")
        }
        if warnedSilentTap, tapEverHeard.load(ordering: .relaxed) {
            warnedSilentTap = false
            onWarning?(Self.systemAudioWarningCause, nil)
        }
        followRate()
        if let pending {
            // The input coming up is given its time, whether or not the one before it still sends.
            if hostSeconds(now) - hostSeconds(pending.since) > Self.switchSeconds { abandonSwitch("it sent no sound: if it is muted, unmute it and choose it again") }
            return
        }
        retryRefused()
        guard pending == nil else { return }
        let sinceCallback = hostSeconds(now) - hostSeconds(lastCallback.load(ordering: .relaxed))
        if sinceCallback > noCallbackGrace {
            // A device that brings no callbacks after a rebuild is given longer each time: rebuilding every 2 s
            // never let a slow start begin (bug 2026-11-25: 17 rebuilds in 98 s, 52 s lost).
            rebuild(reason: "no-callbacks \(Int(sinceCallback)) s")
            noCallbackGrace = min(noCallbackGrace * 2, 30)
            return
        }
        if hostSeconds(now) - hostSeconds(lastAudio.load(ordering: .relaxed)) < 1 {
            noCallbackGrace = 2
            startsWithoutAudio = 0
        }
        // A muted, dead or wrong microphone records a file of silence (review 2026-11-27): said while it can be fixed.
        if !warnedSilentMic, Double(micSilentFrames.load(ordering: .relaxed)) / sampleRate > 30 {
            warnedSilentMic = true
            onWarning?("mic", "The microphone \"\(inputName)\" has sent only silence for 30 s. If you did not mute it, "
                       + "choose another microphone: the recording goes on.")
        } else if warnedSilentMic, micSilentFrames.load(ordering: .relaxed) == 0 {
            warnedSilentMic = false
            onWarning?("mic", nil)
        }
        guard online else { return }
        if !warnedSilentTap, !warnedWriteFailed, !tapEverHeard.load(ordering: .relaxed),
           Double(tapSilentFrames.load(ordering: .relaxed)) / sampleRate > 10 {
            warnedSilentTap = true
            onWarning?(Self.systemAudioWarningCause, "No sound from other apps for 10 s. If the call is playing, allow SHAFT under System Settings → "
                       + "Privacy & Security → Screen & System Audio Recording → System Audio Recording Only.")
        }
        let silent = Double(tapSilentFrames.load(ordering: .relaxed)) / sampleRate
        let loud = Double(micLoudWhileSilent.load(ordering: .relaxed)) / sampleRate
        if outputChanged {
            // The sound went to other speakers or earphones and the tap fell silent with it: a new tap beside the old
            // one, without waiting for the stall below.
            if silent > Double(3 * (tapRestarts + 1)) {
                outputChanged = false
                if let live { beginSwitch(to: live.microphone, cause: .refreshed) }
                return
            }
            if silent == 0 { outputChanged = false }
        }
        if silent > stallThreshold && loud > 2 {
            rebuild(reason: "tap-silent \(Int(silent)) s while mic heard \(Int(loud)) s")
            stallThreshold = min(stallThreshold * 2, 300)   // a truly silent far end must not cause a rebuild loop
        } else if silent == 0 {
            stallThreshold = stallSeconds
        }
    }

    private func warnPaused(_ why: String) {
        guard !warnedPaused else { return }
        warnedPaused = true
        refusal = nil                   // a refusal before it says that the recording goes on
        onWarning?("device", "Nothing is being recorded: \(why). Connect or choose another microphone; "
                   + "the missing time becomes a gap.")
    }

    /// AirPods can change rate while they record (call mode), with no rebuild: resampled from the next callback on.
    private func followRate() {
        guard running, let live, let rate = system.rate(live), rate > 0, rate != sampleRate else { return }
        log("device rate \(Int(sampleRate)) → \(Int(rate)) Hz: resampling to the file's \(Int(fileRate)) Hz")
        io.sync {
            // The pending input may have taken over since: this rate is not its.
            guard UInt32(route.load(ordering: .acquiring) >> 32) == live.generation else { return }
            sampleRate = rate
            resamplePosition = 0
            micSilentFrames.store(0, ordering: .relaxed)        // counted in frames of the old rate
            tapSilentFrames.store(0, ordering: .relaxed)
        }
    }

    /// The input coming up can change rate too, before it takes over (AirPods entering call mode as they open).
    func followPendingRate() {
        guard let pending, let rate = system.rate(pending.source), rate > 0 else { return }
        pendingRate.store(rate.bitPattern, ordering: .relaxed)
    }

    /// The microphone in use is gone but its device goes on calling (the system audio in it), and the next one would not
    /// start: tried again every few seconds.
    private func retryRefused() {
        ticks += 1
        guard running, !refused.isEmpty, ticks % 5 == 0, let live,
              system.inputs().device(live.microphone.uid) != live.device else { return }
        refused = []
        reconsider(cause: nil)
    }

    /// Stops the input and starts it again, or the next microphone when it is gone or will not start (a
    /// disconnected microphone was tried again until Stop, and the rest of the meeting was not recorded).
    func rebuild(reason: String, cause: MeetingInputChange.Cause? = nil) {
        log("rebuilding capture: \(reason)")
        // The gap runs from the last audio written, also across rebuilds that brought none (bug 2026-11-25: each
        // rebuild restarted the gap at its own start, so only 1 of 17 gaps was filled and the file came out short).
        let asked = cause == .chosen
        // A change under way keeps its reason, and so does a choice made while nothing could start.
        let cause = cause ?? pending?.cause ?? (choiceWaits ? .chosen : nil)
        cancelPending()
        if pending != nil { return settleSwitch() }         // the next input has just taken over: nothing to rebuild
        let previous = live
        route.store(0, ordering: .releasing)
        if let live { system.close(live) }
        let ran = running
        running = false
        // Nothing was running: whatever may start by now is tried, also what would not before.
        if !ran { refused = [] }
        let inputs = system.inputs()
        noteInputs(inputs)
        // Started twice with no audio at all: that input is passed over (once is a slow Bluetooth start).
        if ran, reason.hasPrefix("no-callbacks"), let previous {
            startsWithoutAudio += 1
            if startsWithoutAudio > 1 { refused.insert(previous.microphone.uid); startsWithoutAudio = 0 }
        }
        var candidates = inputs.candidates(chosen: chosenUID).filter { !refused.contains($0.uid) }
        if candidates.isEmpty {
            refused = []
            candidates = inputs.candidates(chosen: chosenUID)
        }
        do {
            var failure: (any Error)?
            var started: MeetingSource?
            let frame = framesQueued.load(ordering: .relaxed)
            for microphone in candidates where started == nil {
                do {
                    let source = try open(microphone)
                    io.sync {                       // the IO thread's own state, with no input running
                        sampleRate = source.rate
                        resamplePosition = 0
                        resamplePrevious = (0, 0)
                        pendingGapReason = reason
                        (joinAt, trimLeft) = (0, 0)
                    }
                    do { try startLive(source) } catch { system.close(source); throw error }
                    started = source
                } catch { failure = failure ?? error }
            }
            guard let started else {
                throw failure ?? Self.noMicrophone
            }
            live = started
            micSilentFrames.store(0, ordering: .relaxed)
            tapSilentFrames.store(0, ordering: .relaxed)
            micLoudWhileSilent.store(0, ordering: .relaxed)
            rebuilds.append(["at": iso(Date()), "reason": reason])
            choiceWaits = false
            refusal = nil
            if cause == .chosen, let chosenUID, chosenUID != started.microphone.uid {
                let wanted = candidates.first { $0.uid == chosenUID }
                sayRefused(wanted?.name ?? choiceName, wanted == nil ? "it is not connected"
                           : failure?.localizedDescription ?? "it did not start")
            } else { committedUID = chosenUID }
            if let previous, previous.microphone.uid != started.microphone.uid {
                used(started, at: frame,
                     cause: cause ?? self.cause(leaving: previous.microphone, for: started.microphone, inputs))
            } else if let cause { tell(cause) }
        } catch {
            log("rebuild failed: \(error.localizedDescription); retrying")
            rebuilds.append(["at": iso(Date()), "reason": reason + " (failed: \(error.localizedDescription))"])
            // Said once while it lasts (review 2026-11-27: only logged, the menu still said Recording).
            warnPaused("no microphone could be started (\(error.localizedDescription))")
            // Already paused, that says nothing new: the choice just made is answered too, once. It stays the one tried
            // first, and is refused as any other when only another microphone starts.
            if cause == .chosen { choiceWaits = true }
            if asked {
                let name = candidates.first { $0.uid == chosenUID }?.name ?? choiceName
                refusal = "Could not record from \(quoted(name)) (\(error.localizedDescription))."
            }
        }
    }

    // MARK: changing the microphone (control queue)

    /// How long a new input may take to send audio before the recording stays with the one it has.
    static let switchSeconds = 10.0

    /// Record from this microphone from now on (nil: follow the system default), for this recording.
    /// `name` says it when it is not connected.
    func choose(_ uid: String?, name: String? = nil) {
        control.async { [self] in
            guard !stopped else { return }
            settleSwitch()                          // what has taken over already belongs to the choice before
            chosenUID = uid
            choiceName = name
            choiceWaits = false
            // A missing one changes nothing: those that would not start are not tried again for it.
            if uid == nil || uid.flatMap(system.inputs().device) != nil { refused = [] }
            refusal = nil
            reconsider(cause: .chosen)
        }
    }

    /// A device came or went, or a default changed. macOS sends several of these for one change: looked at once, a
    /// moment after the last.
    func devicesChanged(output: Bool = false) {
        control.async { [self] in
            if output {
                outputChanged = true
                tapRestarts = 0
            }
            changeCount += 1
            let count = changeCount
            control.asyncAfter(deadline: .now() + 0.5) { [weak self] in
                guard let self, !stopped, count == changeCount else { return }
                reconsider(cause: nil)
            }
        }
    }

    /// True when the inputs differ from the last seen: those that would not start may now. SHAFT's own aggregates also
    /// send device changes, and must not have a refused input tried again for ever.
    @discardableResult
    private func noteInputs(_ inputs: MeetingInputs) -> Bool {
        guard inputs != inputsSeen else { return false }
        inputsSeen = inputs
        refused = []
        return true
    }

    /// Moves to the microphone the recording should use now, when it is not the one in use.
    func reconsider(cause: MeetingInputChange.Cause?) {
        settleSwitch()
        let inputs = system.inputs()
        let changed = noteInputs(inputs)
        if let uid = chosenUID, inputs.device(uid) == nil,
           cause == .chosen || uid != committedUID || (pending?.cause == .chosen && pending?.wanted == uid) {
            return refuseMissing(inputs)
        }
        guard running else {
            // Nothing to run beside. SHAFT's own aggregates send device changes too: those are no reason to try again.
            if changed || cause != nil { rebuild(reason: "the microphones changed", cause: cause) }
            return
        }
        guard let live, let target = inputs.candidates(chosen: chosenUID).first(where: { !refused.contains($0.uid) }) else { return }
        let device = inputs.device(target.uid)
        if let pending, pending.source.microphone.uid == target.uid, pending.source.device == device {
            if let cause {                          // now the operator's own wish: refused, it is said
                self.pending?.cause = cause
                self.pending?.wanted = chosenUID
            }
            return
        }
        cancelPending()
        settleSwitch()                              // it may have taken over just before the cancel
        // Its UID back under another device id is another device: the one in use is dead.
        guard self.live?.microphone.uid != target.uid || self.live?.device != device else {
            committedUID = chosenUID
            return tell(cause ?? .refreshed)        // the choice names the one in use
        }
        let current = self.live?.microphone ?? live.microphone
        beginSwitch(to: target, cause: cause ?? self.cause(leaving: current, for: target, inputs))
    }

    private func cause(leaving old: MeetingMicrophone, for new: MeetingMicrophone, _ inputs: MeetingInputs) -> MeetingInputChange.Cause {
        if old.uid == new.uid { return .refreshed }
        if inputs.device(old.uid) == nil { return .disconnected(old.name) }
        if refused.contains(old.uid) { return .stoppedSending(old.name) }
        return new.uid == chosenUID ? .reconnected : .defaultChanged
    }

    /// Brings `microphone` up beside the input in use, which goes on being recorded until the new one sends audio.
    private func beginSwitch(to microphone: MeetingMicrophone, cause: MeetingInputChange.Cause) {
        log("changing to \(microphone.name)")
        do {
            let source = try open(microphone)
            pending = (source, cause, mach_absolute_time(), chosenUID)
            pendingRate.store(source.rate.bitPattern, ordering: .relaxed)       // before the route names it
            let current = route.load(ordering: .acquiring)
            route.store((current >> 32) << 32 | UInt64(source.generation), ordering: .releasing)
            try startIO(source)
        } catch {
            if pending == nil { return refuse(microphone, cause: cause, why: error.localizedDescription) }
            abandonSwitch(error.localizedDescription)
        }
    }

    /// The pending input has taken over (on the IO thread): the one before it is closed.
    func settleSwitch() {
        guard let pending, UInt32(route.load(ordering: .acquiring) >> 32) == pending.source.generation else { return }
        let previous = live
        live = pending.source
        self.pending = nil
        if let previous { system.close(previous) }
        noCallbackGrace = 2
        startsWithoutAudio = 0
        committedUID = pending.wanted               // also when the default changed while the choice came up
        followRate()                                // it may run at another rate than when it was opened
        refusal = nil
        if warnedSilentMic { onWarning?("mic", nil) }
        warnedSilentMic = false
        if previous?.microphone.uid == pending.source.microphone.uid {
            rebuilds.append(["at": iso(Date()), "reason": "restarted beside itself"])
            tell(pending.cause)
        } else {
            tapRestarts = 0
            outputChanged = online                  // its tap is watched as after a change of speakers
            used(pending.source, at: takeoverFrame.load(ordering: .relaxed), cause: pending.cause)
        }
    }

    /// Drops the pending input unless it has just taken over.
    private func cancelPending() {
        guard let pending else { return }
        let taken = UInt64(pending.source.generation) << 32
        let current = route.load(ordering: .acquiring)
        guard current != taken,
              route.compareExchange(expected: current, desired: (current >> 32) << 32, ordering: .acquiringAndReleasing).exchanged
        else { return }
        self.pending = nil
        system.close(pending.source)
    }

    private func abandonSwitch(_ why: String) {
        guard let failed = pending else { return }
        cancelPending()
        guard pending == nil else { return settleSwitch() }
        refuse(failed.source.microphone, cause: failed.cause, why: why)
    }

    /// `microphone` would not start: a choice goes back to the one before it, and the next possible input is tried.
    private func refuse(_ microphone: MeetingMicrophone, cause: MeetingInputChange.Cause, why: String) {
        log("\(microphone.name) was not used: \(why)")
        // The same microphone would not run beside itself. The one running is kept, unless its device is gone: what else
        // is wrong with it the watchdog finds out.
        if cause == .refreshed {
            if system.inputs().device(microphone.uid) != live?.device { return rebuild(reason: "restart beside itself failed") }
            // Only a new tap hears the others again after a change of speakers, also when nobody speaks here: tried once
            // more, then by stopping this one for a moment.
            guard online else { return }
            tapRestarts += 1
            if tapRestarts < 2 { outputChanged = true } else {
                tapRestarts = 0
                rebuild(reason: "no second tap beside the one in use")
            }
            return
        }
        refused.insert(microphone.uid)
        if cause == .chosen { sayRefused(microphone.name, why) }
        reconsider(cause: nil)
    }

    /// The microphone just chosen is not connected, or left before it took over: the one in use goes on (review
    /// 2026-12-30: the recording moved to the default, and nobody was told). When that one does not work either, the
    /// next that does.
    private func refuseMissing(_ inputs: MeetingInputs) {
        let name = choiceName
        cancelPending()
        settleSwitch()
        chosenUID = committedUID
        choiceWaits = false
        let sinceCallback = hostSeconds(mach_absolute_time()) - hostSeconds(lastCallback.load(ordering: .relaxed))
        if running, let live, inputs.device(live.microphone.uid) == live.device, sinceCallback < max(2, noCallbackGrace) {
            sayRefused(name, "it is not connected")
            return reconsider(cause: nil)
        }
        rebuild(reason: "the microphone in use does not answer")
        sayRefused(name, "it is not connected")     // after the change, so it names the one recording now
        tell(.refreshed)
    }

    private func quoted(_ name: String?) -> String { name.map { "\"\($0)\"" } ?? "the microphone you chose" }

    private func sayRefused(_ name: String?, _ why: String) {
        chosenUID = committedUID
        refusal = "Could not record from \(quoted(name)) (\(why))."
    }

    /// A microphone starts being recorded: noted in the sidecar and, after the first, in the timeline.
    private func used(_ source: MeetingSource, at frame: Int, cause: MeetingInputChange.Cause?) {
        let at = Double(frame) / fileRate
        inputsUsed.append(["at": at, "device": source.microphone.name, "uid": source.microphone.uid,
                           "reason": cause?.name ?? "start"])
        guard let cause else { return }
        log("recording from \(source.microphone.name): \(cause.name)")
        record(MeetingGap(start: at, end: at, reason: "Microphone changed to \(source.microphone.name)"))
        tell(cause)
    }

    private func tell(_ cause: MeetingInputChange.Cause) {
        guard let live else { return }
        onInput?(MeetingInputChange(microphone: live.microphone, chosenUID: chosenUID, cause: cause))
    }

    /// Stop and finalise the file; the sidecar (also written next to the file) is returned. Runs on the control queue,
    /// so it never races the watchdog. `reason` is said in the sidecar when SHAFT stopped it by itself.
    func stop(by reason: String? = nil) -> [String: Any] {
        control.sync { () -> [String: Any] in
        if let finished { return finished }
        timer?.cancel()
        timer = nil
        writer?.cancel()
        writer = nil
        let ended = (wall: mach_continuous_time(), host: mach_absolute_time())     // before the teardown takes its time
        stopped = true
        cancelPending()
        settleSwitch()                          // a takeover that beat the cancel
        closeAll()
        io.sync {}                              // the last callback is over: its audio and its gap are counted
        drain()                                 // room in the queue for the padding below
        // Audio that never came before the stop is still time on the meeting's clock: pad it, as a gap.
        let missing = hostSeconds(ended.wall) - hostSeconds(lastAudioWall.load(ordering: .relaxed))
        if file != nil, missing > 0.5 {
            countUnrecorded(until: ended.host)
            fillGap(seconds: missing, reason: "no audio before stop")
        }
        drain()
        var finalise: OSStatus = noErr
        if let f = file { finalise = ExtAudioFileDispose(f); file = nil }
        // The writes the file accepted are not proof the audio is readable (the encoder can still fail at the dispose):
        // the length is read back from the file itself.
        let accepted = Double(framesWritten.load(ordering: .relaxed)) / fileRate
        let held = Self.secondsInFile(url)
        let seconds = held ?? 0
        let lost = Double(framesLost.load(ordering: .relaxed)) / fileRate
        var problems: [String] = []
        if lost > 0 {
            problems.append(String(format: "%.1f s of audio could not be written (OSStatus %d)", lost,
                                   lastWriteError.load(ordering: .relaxed)))
        }
        // Time with no microphone is a problem of the recording, and the sidecar said none.
        let unrecorded = unrecorded.load(ordering: .relaxed) / 1000
        if unrecorded > 0 { problems.append("\(unrecorded) s of the meeting were not recorded: no microphone was sending audio") }
        if finalise != noErr { problems.append("the file could not be finalised (OSStatus \(finalise))") }
        if held == nil, accepted > 0 {
            problems.append(String(format: "the file holds no readable audio of the %.1f s recorded", accepted))
        } else if accepted - seconds > 1 {
            problems.append(String(format: "the file holds %.1f s of the %.1f s recorded", seconds, accepted))
        }
        if !problems.isEmpty { log("stop: " + problems.joined(separator: "; ")) }
        var sidecar: [String: Any] = [
            "started": iso(started), "ended": iso(Date()), "mode": online ? "online" : "inperson",
            "input_device": inputName, "input_device_uid": live?.microphone.uid ?? "?", "input_chosen": chosenUID ?? "default", "inputs": inputsUsed, "sample_rate": fileRate, "channels": Int(channels),
            "channel_map": online ? ["mic", "system"] : ["mic"], "seconds": seconds,
            "input_buffers": live?.bufferChannels ?? [], "mic_buffers": live?.micBuffers ?? 0,
            "gaps": gaps.map { gap -> [String: Any] in
                var row: [String: Any] = ["start": gap.start, "end": gap.end, "reason": gap.reason]
                if let wall = gap.wallSeconds { row["wall_seconds"] = wall }
                return row
            }, "rebuilds": rebuilds,
            "seconds_lost": lost, "problems": problems,
        ]
        if let reason { sidecar["stopped_by"] = reason }
        let side = url.deletingPathExtension().appendingPathExtension("json")
        if let data = try? JSONSerialization.data(withJSONObject: sidecar, options: [.prettyPrinted, .sortedKeys]) {
            try? data.write(to: side)
        }
        log(String(format: "stopped: %.1f s written, %d gap(s)", seconds, gaps.count))
        finished = sidecar
        return sidecar
        }
    }
}

