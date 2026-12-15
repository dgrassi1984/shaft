import AVFoundation
import Foundation

/// A reply in the instance's server voice for the Apple Watch. The watch cannot reach the server, so it cannot speak
/// a voice of the server's itself: the device that answers it (the iPhone, or the Mac through the iCloud mailbox) has
/// each sentence made and sends it as a small AAC clip. Without these clips the watch would speak in its own system
/// voice, not the voice the Mac and the iPhone use for the same instance.
public enum WatchSpeech {
    /// How long the server may take for one sentence; the first also waits for an engine that has to load. The watch
    /// waits a little longer for each clip (`WatchSpeechClip.wait`), so it never gives up on one still being made.
    static var firstSentencePatience: Duration { .seconds(WatchSpeechClip.firstRenderSeconds) }
    static var sentencePatience: Duration { .seconds(WatchSpeechClip.renderSeconds) }
    /// What the mailbox may carry in one reply: a CloudKit record holds at most 1 MB, sealed and with the text.
    public static let mailboxBudget = 600 * 1024

    /// Each sentence of `reply` in its server voice, handed to `each` as soon as it is made, in order: AAC, or empty
    /// data for a sentence the server could not say (the watch says that one in its own voice). Nothing for a reply
    /// whose voice is not the server's. `each` returns false to stop: no further sentence is asked for.
    @MainActor
    public static func clips(for reply: WatchReplyPayload, client: APIClient,
                             each: (Int, Data) async -> Bool) async {
        guard let speech = ServerSpeech(client: client, voice: reply.voice) else { return }
        var serverDown = false
        for (index, sentence) in reply.spoken.enumerated() {
            if Task.isCancelled { return }
            var clip = Data()
            if !serverDown {
                let patience = index == 0 ? firstSentencePatience : sentencePatience
                if let made = await render(sentence, with: speech, within: patience) {
                    clip = made
                } else {
                    // Asking again for every sentence would hold the watch back on each one: its own voice says the
                    // rest at once.
                    serverDown = true
                }
            }
            guard await each(index, clip) else { return }
        }
    }

    /// The reply with its clips inside, for the mailbox: those that fit `budget`; past it nothing more is made (the
    /// answer would wait for audio it cannot carry) and the watch's voice reads on.
    @MainActor
    public static func embedding(_ reply: WatchReplyPayload, client: APIClient,
                                 budget: Int = mailboxBudget) async -> WatchReplyPayload {
        guard reply.hasServerVoice, !reply.spoken.isEmpty else { return reply }
        var out = reply
        var made: [Data] = []
        var used = 0
        await clips(for: reply, client: client) { _, clip in
            guard used + clip.count <= budget else { return false }
            made.append(clip)
            used += clip.count
            return true
        }
        out.speech = made.contains(where: { !$0.isEmpty }) ? made : nil
        return out
    }

    /// One sentence as AAC, or nil when the server refuses, fails or takes longer than `patience`.
    static func render(_ sentence: String, with speech: ServerSpeech, within patience: Duration) async -> Data? {
        await withTaskGroup(of: Data?.self) { group in
            group.addTask {
                var samples = Data()
                var rate = 0.0
                do {
                    for try await piece in speech.speak(sentence) {
                        samples.append(piece.samples)
                        rate = piece.sampleRate
                    }
                } catch {
                    return nil
                }
                guard !samples.isEmpty, rate > 0 else { return nil }
                return try? encode(samples, sampleRate: rate)
            }
            group.addTask {
                try? await Task.sleep(for: patience)
                return nil
            }
            let first = await group.next() ?? nil
            group.cancelAll()
            return first
        }
    }

    /// 16-bit little-endian mono samples as AAC in an MPEG-4 container. Measured on macOS: about 33 KB of container
    /// plus 4 KB a second at 24 kHz (Pocket), 8 KB a second at 44.1 kHz (ZONOS); the encoder ignores a requested bit
    /// rate here, so none is asked for. A clip too big for a WatchConnectivity message goes as a file.
    static func encode(_ samples: Data, sampleRate: Double) throws -> Data {
        guard let format = AVAudioFormat(standardFormatWithSampleRate: sampleRate, channels: 1) else {
            throw CocoaError(.coderInvalidValue)
        }
        let count = samples.count / 2
        guard count > 0, let buffer = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: AVAudioFrameCount(count)),
              let out = buffer.floatChannelData?[0] else { throw CocoaError(.coderInvalidValue) }
        buffer.frameLength = AVAudioFrameCount(count)
        samples.withUnsafeBytes { raw in
            for i in 0..<count {
                out[i] = Float(Int16(littleEndian: raw.loadUnaligned(fromByteOffset: i * 2, as: Int16.self))) / 32768
            }
        }
        let url = FileManager.default.temporaryDirectory.appending(path: "watch-speech-\(UUID().uuidString).m4a")
        defer { try? FileManager.default.removeItem(at: url) }
        let settings: [String: Any] = [AVFormatIDKey: kAudioFormatMPEG4AAC, AVSampleRateKey: sampleRate,
                                       AVNumberOfChannelsKey: 1]
        do {
            let file = try AVAudioFile(forWriting: url, settings: settings, commonFormat: .pcmFormatFloat32,
                                       interleaved: false)
            try file.write(from: buffer)
        }   // the file is closed (and its header written) when it goes out of scope
        return try Data(contentsOf: url)
    }
}
