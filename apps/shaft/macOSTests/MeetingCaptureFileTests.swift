import AudioToolbox
import SHAFTKit
import Synchronization
import XCTest

/// The meeting file the Mac writes. Bug 2026-11-27: AirPods in a call run at 24 kHz, where the AAC encoder refused the
/// bit rate asked for, then every write, and a 17-minute meeting became a 28-byte file. The file is now IMA4 in a CAF,
/// which has no bit rate to refuse and, cut short by a quit or a crash, still holds the audio written before it.
final class MeetingCaptureFileTests: XCTestCase {
    private func url(_ name: String) -> URL {
        FileManager.default.temporaryDirectory.appending(path: "\(name)-\(UUID().uuidString).caf")
    }

    /// Writes `seconds` of a tone and returns the open file (the caller disposes it, or does not: a crash).
    private func write(to url: URL, seconds: Double, sampleRate: Double, online: Bool) throws -> ExtAudioFileRef {
        let capture = MeetingCapture(online: online, url: url, stallSeconds: 20)
        capture.sampleRate = sampleRate
        capture.fileRate = sampleRate
        let ch = capture.channels
        var fmt = capture.clientFormat(sampleRate)
        let file = try capture.openFile(fmt: &fmt)
        let frames = 1024
        let buffer = UnsafeMutablePointer<Float>.allocate(capacity: frames * Int(ch))
        defer { buffer.deallocate() }
        for block in 0..<Int(seconds * sampleRate) / frames {
            for i in 0..<frames * Int(ch) { buffer[i] = 0.3 * sin(Float(block * frames + i) * 0.05) }
            var list = AudioBufferList(mNumberBuffers: 1, mBuffers: AudioBuffer(mNumberChannels: ch,
                                       mDataByteSize: UInt32(frames * Int(ch) * 4), mData: buffer))
            XCTAssertEqual(ExtAudioFileWrite(file, UInt32(frames), &list), noErr, "write at \(Int(sampleRate)) Hz")
        }
        return file
    }

    func testEveryMicrophoneRateGivesAFileThatHoldsTheAudio() throws {
        for rate in [16_000.0, 24_000, 44_100, 48_000] {
            for online in [true, false] {
                let path = url("meeting")
                defer { try? FileManager.default.removeItem(at: path) }
                XCTAssertEqual(ExtAudioFileDispose(try write(to: path, seconds: 2, sampleRate: rate, online: online)), noErr)
                let held = try XCTUnwrap(MeetingCapture.secondsInFile(path), "no audio at \(Int(rate)) Hz, online \(online)")
                XCTAssertEqual(held, 2, accuracy: 0.1, "at \(Int(rate)) Hz, online \(online)")
            }
        }
    }

    /// A recording SHAFT stopped by itself keeps all its audio and says why; one the operator stopped says nothing.
    func testAnAutomaticStopSavesTheAudioAndItsReason() throws {
        for reason in [MeetingEndReason.callEnded.rawValue, nil] {
            let path = url("stopped"), side = path.deletingPathExtension().appendingPathExtension("json")
            defer { for p in [path, side] { try? FileManager.default.removeItem(at: p) } }
            let capture = MeetingCapture(online: true, url: path, stallSeconds: 20)
            capture.sampleRate = 48_000
            try capture.openWriter()
            capture.lastAudioWall.store(mach_continuous_time(), ordering: .relaxed)
            let tone = UnsafeMutablePointer<Float>.allocate(capacity: 2 * 48_000)
            defer { tone.deallocate() }
            for i in 0..<2 * 48_000 { tone[i] = 0.3 * sin(Float(i) * 0.05) }
            for _ in 0..<3 { capture.write(tone, frames: 48_000) }      // still queued when the stop comes
            _ = capture.stop(by: reason)
            XCTAssertEqual(try XCTUnwrap(MeetingCapture.secondsInFile(path)), 3, accuracy: 0.1)
            let fields = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(contentsOf: side)) as? [String: Any])
            XCTAssertEqual(fields["stopped_by"] as? String, reason)
            XCTAssertNotNil(fields["ended"])
            XCTAssertEqual(fields["problems"] as? [String], [])
        }
    }

    /// Review 2026-11-27: a quit or crash while recording left an .m4a without its index. A CAF copied before its
    /// writer was closed (what a crash leaves) opens after trimming, with the audio written so far.
    func testAFileCutShortStillHoldsItsAudio() throws {
        let path = url("open"), copy = url("crashed")
        defer { for p in [path, copy] { try? FileManager.default.removeItem(at: p) } }
        let file = try write(to: path, seconds: 3, sampleRate: 48_000, online: true)
        try FileManager.default.copyItem(at: path, to: copy)
        ExtAudioFileDispose(file)
        try MeetingFiles.trimPartialPacket(of: copy)
        let held = try XCTUnwrap(MeetingCapture.secondsInFile(copy), "a cut-short CAF opens no audio")
        XCTAssertGreaterThan(held, 2)
        XCTAssertTrue(MeetingCapture.recover(copy))
        let side = copy.deletingPathExtension().appendingPathExtension("json")
        defer { try? FileManager.default.removeItem(at: side) }
        let fields = try XCTUnwrap(try JSONSerialization.jsonObject(with: Data(contentsOf: side)) as? [String: Any])
        XCTAssertNotNil(fields["ended"])
        XCTAssertTrue(((fields["problems"] as? [String]) ?? []).contains { $0.contains("recovered") })
    }

    /// The 28-byte file of 2026-11-27 holds nothing: it is kept, never sent.
    func testAFileWithNoAudioIsNotSent() throws {
        let path = FileManager.default.temporaryDirectory.appending(path: "empty-\(UUID().uuidString).m4a")
        defer { try? FileManager.default.removeItem(at: path) }
        try (Data([0, 0, 0, 0x1c]) + Data("ftypM4A ".utf8) + Data(count: 16)).write(to: path)
        XCTAssertNil(MeetingCapture.secondsInFile(path))
        XCTAssertFalse(MeetingCapture.recover(path))
    }

    /// AirPods switching to call mode mid-meeting: the device runs at 24 kHz, the file stays at 48 kHz. The IO thread
    /// resamples (the writer's client format never changes mid-file), so a second of audio is a second in the file.
    func testADeviceRateChangeIsResampledToTheFilesRate() {
        let capture = MeetingCapture(online: false, url: url("rate"), stallSeconds: 20)
        capture.fileRate = 48_000
        capture.sampleRate = 24_000
        var total = 0
        for _ in 0..<(24_000 / 512) {
            for i in 0..<512 { capture.scratch[i] = Float(i) / 512 }
            total += capture.resample(512, from: 24_000)
        }
        XCTAssertEqual(Double(total), 2 * Double(24_000 / 512 * 512), accuracy: 4)
    }

    /// Codex review 2026-11-27: hours asleep were filled with silence in one IO callback (a stall), or capped and the
    /// rest lost unsaid. A long gap is marked with its clock length, not filled.
    func testALongGapIsMarkedNotFilled() throws {
        let path = url("gap")
        defer { try? FileManager.default.removeItem(at: path) }
        let capture = MeetingCapture(online: true, url: path, stallSeconds: 20)
        try capture.openWriter()
        capture.fillGap(seconds: 3600, reason: "no audio (the Mac asleep, or a stall)")
        capture.fillGap(seconds: 59, reason: "rebuild")
        capture.control.sync { capture.drain() }
        XCTAssertEqual(capture.gaps.first?.wallSeconds, 3600)
        XCTAssertEqual(capture.gaps.first?.end, 0)
        XCTAssertEqual(capture.gaps.last?.end ?? 0, 59, accuracy: 0.01)
        XCTAssertEqual(capture.framesLost.load(ordering: .relaxed), 0, "write error \(capture.lastWriteError.load(ordering: .relaxed))")
        XCTAssertEqual(capture.framesWritten.load(ordering: .relaxed), 59 * 48_000)
        ExtAudioFileDispose(capture.file!)
    }

    /// Bug 2026-11-30: the writer was `ExtAudioFileWriteAsync` with a 70 s buffer, which writes nothing to the file
    /// until that buffer is full. macOS ended SHAFT (out of swap) 13 minutes into a meeting and the last 63 s were
    /// gone; a recording ended after 48 s held no audio at all. Queued audio now reaches the file at every drain
    /// (four times a second), so a copy taken without closing the file (what a kill leaves) holds it.
    func testQueuedAudioIsInTheFileBeforeItIsClosed() throws {
        let path = url("killed"), copy = url("killed-copy")
        defer { for p in [path, copy] { try? FileManager.default.removeItem(at: p) } }
        let capture = MeetingCapture(online: true, url: path, stallSeconds: 20)
        try capture.openWriter()
        capture.startWriter()                                                   // the recording's own timer
        let frames = 512
        for block in 0..<(5 * 48_000 / frames) {
            for i in 0..<frames * 2 { capture.scratch[i] = 0.3 * sin(Float(block * frames + i) * 0.05) }
            capture.write(capture.scratch, frames: frames)
        }
        Thread.sleep(forTimeInterval: 0.8)                                      // a few writer ticks, no explicit drain
        try FileManager.default.copyItem(at: path, to: copy)                    // the file as a kill leaves it
        try MeetingFiles.trimPartialPacket(of: copy)
        let held = try XCTUnwrap(MeetingCapture.secondsInFile(copy), "a file never closed opens no audio")
        XCTAssertGreaterThan(held, 4.9, "queued audio was not in the file before it was closed")
        XCTAssertEqual(capture.framesLost.load(ordering: .relaxed), 0)
        XCTAssertEqual(capture.framesWritten.load(ordering: .relaxed), capture.framesQueued.load(ordering: .relaxed))
        ExtAudioFileDispose(capture.file!)
    }

    /// The queue between the IO thread and the writer keeps frames in order across its wrap, and a push it has no room
    /// for is refused, not written over unwritten audio.
    func testTheFrameRingKeepsOrderAcrossTheWrapAndRefusesWhenFull() {
        let ring = MeetingFrameRing(frames: 10, channels: 2)
        var next: Float = 0, expected: Float = 0
        var source = [Float](repeating: 0, count: 14)
        for round in 0..<25 {
            let n = 3 + round % 5                          // 3...7 frames, so the runs cross the end of the storage
            for i in 0..<n * 2 { source[i] = next + Float(i) }
            XCTAssertEqual(source.withUnsafeBufferPointer { ring.push($0.baseAddress!, frames: n) }, n)
            next += Float(n * 2)
            ring.drain { start, frames in
                for i in 0..<frames * 2 { XCTAssertEqual(start[i], expected, "round \(round)"); expected += 1 }
            }
        }
        XCTAssertEqual(expected, next)
        XCTAssertEqual(source.withUnsafeBufferPointer { ring.push($0.baseAddress!, frames: 7) }, 7)
        XCTAssertEqual(source.withUnsafeBufferPointer { ring.push($0.baseAddress!, frames: 7) }, 3, "a full ring took more than it holds")
        XCTAssertEqual(ring.count, 10)
    }

    /// The stop writes what is still queued before closing the file.
    func testStopWritesWhatIsStillQueued() throws {
        let path = url("stop")
        defer {
            try? FileManager.default.removeItem(at: path)
            try? FileManager.default.removeItem(at: path.deletingPathExtension().appendingPathExtension("json"))
        }
        let capture = MeetingCapture(online: false, url: path, stallSeconds: 20)
        try capture.openWriter()
        capture.lastAudioWall.store(mach_continuous_time(), ordering: .relaxed)
        for i in 0..<48_000 { capture.scratch[i % 65_536] = 0.2 * sin(Float(i) * 0.05) }
        for _ in 0..<(2 * 48_000 / 4_800) { capture.write(capture.scratch, frames: 4_800) }
        let sidecar = capture.stop()
        XCTAssertEqual(sidecar["seconds"] as? Double ?? 0, 2, accuracy: 0.05)
        XCTAssertEqual(sidecar["problems"] as? [String], [])
    }
}
