import AVFoundation
import Foundation
import Testing
@testable import SHAFTKit

struct DictationRefinementTests {
    // MARK: - Helpers

    private func readUInt16LE(_ data: Data, at offset: Int) -> UInt16 {
        UInt16(data[offset]) | (UInt16(data[offset + 1]) << 8)
    }

    private func readUInt32LE(_ data: Data, at offset: Int) -> UInt32 {
        UInt32(data[offset])
            | (UInt32(data[offset + 1]) << 8)
            | (UInt32(data[offset + 2]) << 16)
            | (UInt32(data[offset + 3]) << 24)
    }

    private func readInt16LE(_ data: Data, at offset: Int) -> Int16 {
        Int16(bitPattern: readUInt16LE(data, at: offset))
    }

    private func ascii(_ data: Data, _ range: Range<Int>) -> String {
        String(decoding: data[range], as: UTF8.self)
    }

    private func makeSineBuffer(sampleRate: Double, channels: AVAudioChannelCount, frames: AVAudioFrameCount,
                                frequency: Double = 440) throws -> AVAudioPCMBuffer {
        let format = try #require(AVAudioFormat(standardFormatWithSampleRate: sampleRate, channels: channels))
        let buffer = try #require(AVAudioPCMBuffer(pcmFormat: format, frameCapacity: frames))
        buffer.frameLength = frames
        let channelData = try #require(buffer.floatChannelData)
        for ch in 0..<Int(channels) {
            for i in 0..<Int(frames) {
                channelData[ch][i] = Float(sin(2.0 * .pi * frequency * Double(i) / sampleRate) * 0.5)
            }
        }
        return buffer
    }

    // MARK: - Refinement budget

    @Test func timeoutScalesWithAudioAndRespectsFloorAndCap() {
        let coworkFloor: Duration = .milliseconds(2500)
        let short = DictationRefinementBudget.timeout(floor: coworkFloor, audioSeconds: 0.2)
        #expect(short >= coworkFloor && short < .milliseconds(2600))
        let medium = DictationRefinementBudget.timeout(floor: coworkFloor, audioSeconds: 47)
        #expect(medium > coworkFloor && medium >= .seconds(16))
        #expect(DictationRefinementBudget.timeout(floor: .seconds(20), audioSeconds: 120) == .seconds(60))
        #expect(DictationRefinementBudget.timeout(floor: .seconds(4), audioSeconds: -1) == .seconds(4))
        #expect(DictationRefinementBudget.timeout(floor: .seconds(61), audioSeconds: 120) == .seconds(61))
    }

    // MARK: - DictationClip (WAV encoding, quantization, length, cap)

    @Test func wavHeaderFieldsLengthAndSamplesAreValidPCM16() throws {
        var clip = DictationClip()
        let count = 3_200 // exactly 0.2 s at 16 kHz
        var floats = [Float](repeating: 0, count: count)
        floats[0] = 0.0
        floats[1] = 1.0
        floats[2] = -1.0
        floats[3] = 0.5
        floats[4] = -0.5
        floats[5] = 2.5          // clamped to +1
        floats[6] = -2.5         // clamped to -1
        floats[7] = .nan         // mapped to 0
        clip.append(floats)

        #expect(!clip.overflowed)
        #expect(clip.sampleCount == count)
        #expect(clip.duration == 0.2)

        let wav = try #require(clip.wavData())
        let expectedDataBytes = count * 2
        #expect(wav.count == 44 + expectedDataBytes)
        #expect(DictationRefinementBudget.audioSeconds(in: wav) == 0.2)
        #expect(DictationRefinementBudget.audioSeconds(in: Data()) == 0)

        // RIFF header
        #expect(ascii(wav, 0..<4) == "RIFF")
        #expect(readUInt32LE(wav, at: 4) == UInt32(36 + expectedDataBytes))
        #expect(ascii(wav, 8..<12) == "WAVE")
        // fmt chunk
        #expect(ascii(wav, 12..<16) == "fmt ")
        #expect(readUInt32LE(wav, at: 16) == 16)          // PCM subchunk size
        #expect(readUInt16LE(wav, at: 20) == 1)           // PCM format
        #expect(readUInt16LE(wav, at: 22) == 1)           // mono
        #expect(readUInt32LE(wav, at: 24) == 16_000)      // sample rate
        #expect(readUInt32LE(wav, at: 28) == 32_000)      // byte rate = 16000 * 1 * 2
        #expect(readUInt16LE(wav, at: 32) == 2)           // block align = 1 * 2
        #expect(readUInt16LE(wav, at: 34) == 16)          // bits per sample
        // data chunk
        #expect(ascii(wav, 36..<40) == "data")
        #expect(readUInt32LE(wav, at: 40) == UInt32(expectedDataBytes))

        // First eight quantized samples
        #expect(readInt16LE(wav, at: 44 + 0) == 0)
        #expect(readInt16LE(wav, at: 44 + 2) == Int16.max)
        #expect(readInt16LE(wav, at: 44 + 4) == Int16.min)
        #expect(readInt16LE(wav, at: 44 + 6) == 16_384)
        #expect(readInt16LE(wav, at: 44 + 8) == -16_384)
        #expect(readInt16LE(wav, at: 44 + 10) == Int16.max)
        #expect(readInt16LE(wav, at: 44 + 12) == Int16.min)
        #expect(readInt16LE(wav, at: 44 + 14) == 0)
    }

    @Test func clipShorterThanMinimumDurationReturnsNilWav() {
        var clip = DictationClip()
        clip.append([Float](repeating: 0.1, count: 3_199)) // 0.1999375 s < 0.2 s
        #expect(clip.wavData() == nil)
    }

    @Test func clipCapAt120SecondsStopsKeepingAndRefusesToEncode() {
        #expect(DictationClip.maxSeconds == 120)
        #expect(DictationClip.maxSamples == 16_000 * 120)

        var clip = DictationClip(maxSamples: 4_000)
        clip.append([Float](repeating: 0.2, count: 3_200))
        #expect(!clip.overflowed)
        #expect(clip.wavData() != nil)

        // Exactly at cap still succeeds.
        clip.append([Float](repeating: 0.2, count: 800))
        #expect(!clip.overflowed)
        #expect(clip.sampleCount == 4_000)
        #expect(clip.wavData()?.count == 44 + 4_000 * 2)

        // One sample over the cap triggers overflow, frees samples, and blocks WAV output.
        clip.append([0.1])
        #expect(clip.overflowed)
        #expect(clip.isEmpty)
        #expect(clip.wavData() == nil)

        // Subsequent appends stay ignored.
        clip.append([Float](repeating: 0.1, count: 3_200))
        #expect(clip.overflowed)
        #expect(clip.isEmpty)
        #expect(clip.wavData() == nil)
    }

    @Test func audioCaptureDurationTracksBufferedSamples() {
        let capture = DictationAudioCapture()
        #expect(capture.duration == 0)
        capture.append(int16: [Int16](repeating: 0, count: 8_000))
        #expect(capture.duration == 0.5)
        #expect(capture.finish() != nil)
        #expect(capture.duration == 0)
    }

    @Test func audioCaptureResamplesStereo48kHzAndHandlesFormatChange() throws {
        let capture = DictationAudioCapture()
        let stereo48k = try makeSineBuffer(sampleRate: 48_000, channels: 2, frames: 24_000) // 0.5 s
        let mono44k = try makeSineBuffer(sampleRate: 44_100, channels: 1, frames: 22_050)   // 0.5 s
        capture.append(stereo48k)
        capture.append(mono44k)

        let wav = try #require(capture.finish())
        #expect(ascii(wav, 0..<4) == "RIFF")
        #expect(readUInt16LE(wav, at: 22) == 1)
        #expect(readUInt32LE(wav, at: 24) == 16_000)
        #expect(readUInt16LE(wav, at: 34) == 16)
        let sampleCount = Int(readUInt32LE(wav, at: 40)) / 2
        // ~1.0 s at 16 kHz = ~16,000 samples (allow small resampler filter latency tolerance).
        #expect(abs(sampleCount - 16_000) < 500)
        // Second finish returns nil (buffer already released).
        #expect(capture.finish() == nil)
    }

    @Test func audioCaptureOverflowDropsAudioAndReturnsNil() throws {
        let capture = DictationAudioCapture(maxSamples: 4_000)
        let oneSecond48k = try makeSineBuffer(sampleRate: 48_000, channels: 1, frames: 48_000)
        capture.append(oneSecond48k)
        #expect(capture.overflowed)
        #expect(capture.finish() == nil)
        #expect(capture.overflowed)
    }

    // MARK: - DictationSpan (span replacement and edit tracking)

    private func makeSpan(base: String, heard: String) -> (span: DictationSpan, text: String) {
        var dictation = DictationText(base: base)
        if !heard.isEmpty {
            dictation.apply(TranscriptEvent(text: heard, isFinal: true, at: 0))
        }
        return (dictation.span, dictation.text)
    }

    @Test func unchangedSpanIsReplacedWithEmptyOrExistingBase() {
        var emptyBase = makeSpan(base: "", heard: "ricordami il deploy")
        #expect(emptyBase.span.apply(refined: "Ricordami il deploy.", to: emptyBase.text) == "Ricordami il deploy.")

        var gluedBase = makeSpan(base: "Ciao,", heard: "tutto bene")
        #expect(gluedBase.text == "Ciao, tutto bene")
        #expect(gluedBase.span.apply(refined: "Tutto bene?", to: gluedBase.text) == "Ciao, Tutto bene?")

        var newlineBase = makeSpan(base: "First line\n", heard: "second line")
        #expect(newlineBase.text == "First line\nsecond line")
        #expect(newlineBase.span.apply(refined: "Second line.", to: newlineBase.text) == "First line\nSecond line.")
    }

    @Test func editedSpanIsKeptAndRefinementDropped() {
        var inside = makeSpan(base: "Note:", heard: "check the build")
        inside.span.trackEdit(to: "Note: check the tests")
        #expect(!inside.span.isIntact)
        #expect(inside.span.apply(refined: "Check the build.", to: "Note: check the tests") == nil)

        var deleted = makeSpan(base: "Note:", heard: "check the build")
        #expect(deleted.span.apply(refined: "Check the build.", to: "Note: check") == nil)

        // Glued edit at end of span (e.g. operator pluralized or added punctuation) counts as editing the span.
        var gluedEnd = makeSpan(base: "", heard: "check the build")
        #expect(gluedEnd.span.apply(refined: "Check the build.", to: "check the builds") == nil)

        var punctuatedEnd = makeSpan(base: "", heard: "check the build")
        #expect(punctuatedEnd.span.apply(refined: "Check the build.", to: "check the build.") == nil)

        // Glued edit at start of span counts as editing the span.
        var gluedStart = makeSpan(base: "", heard: "build")
        #expect(gluedStart.span.apply(refined: "Build.", to: "rebuild") == nil)
    }

    @Test func textMovedByEarlierEditsStillReplacesOnlyTheDictatedSpan() {
        // Inserted text before the span.
        var insertedBefore = makeSpan(base: "Draft.", heard: "apple text")
        insertedBefore.span.trackEdit(to: "Urgent: Draft. apple text")
        #expect(insertedBefore.span.isIntact)
        #expect(insertedBefore.span.apply(refined: "Refined text.", to: "Urgent: Draft. apple text")
                == "Urgent: Draft. Refined text.")

        // Deleted all text before the span.
        var deletedBefore = makeSpan(base: "Old prefix.", heard: "apple text")
        deletedBefore.span.trackEdit(to: "apple text")
        #expect(deletedBefore.span.isIntact)
        #expect(deletedBefore.span.apply(refined: "Refined text.", to: "apple text") == "Refined text.")

        // Edited words before the span.
        var editedBefore = makeSpan(base: "Before.", heard: "apple text")
        editedBefore.span.trackEdit(to: "After. apple text")
        #expect(editedBefore.span.isIntact)
        #expect(editedBefore.span.apply(refined: "Refined text.", to: "After. apple text") == "After. Refined text.")

        // Duplicate words inserted before the span stay unambiguous.
        var duplicate = makeSpan(base: "", heard: "hello")
        duplicate.span.trackEdit(to: "hello hello")
        #expect(duplicate.span.isIntact)
        // Inserting "hello " before vs " hello" after is tracked cleanly; replacing either replaces one "hello".
        let result = duplicate.span.apply(refined: "Hello.", to: "hello hello")
        #expect(result == "Hello. hello" || result == "hello Hello.")

        // Unambiguous duplicate when base already contained the same phrase before dictation.
        var existingDuplicate = makeSpan(base: "hello", heard: "hello")
        #expect(existingDuplicate.text == "hello hello")
        existingDuplicate.span.trackEdit(to: "Say hello hello")
        #expect(existingDuplicate.span.apply(refined: "Hello!", to: "Say hello hello") == "Say hello Hello!")
    }

    @Test func sequentialEditsBeforeAndAfterSpanPreserveExactReplacement() {
        var item = makeSpan(base: "Intro:", heard: "apple words")
        item.span.trackEdit(to: "Header\nIntro: apple words")
        #expect(item.span.isIntact)
        item.span.trackEdit(to: "Header\nIntro: apple words — thanks")
        #expect(item.span.isIntact)
        #expect(item.span.apply(refined: "Whisper words.", to: "Header\nIntro: apple words — thanks")
                == "Header\nIntro: Whisper words. — thanks")
    }

    @Test func emptyRefinementDropsSilentlyAndEmptyHeardInsertsOnlyWhenUnchanged() {
        var nonEmpty = makeSpan(base: "Hi", heard: "there")
        #expect(nonEmpty.span.apply(refined: "   \n ", to: "Hi there") == nil)

        var emptyHeard = makeSpan(base: "Hi", heard: "")
        #expect(emptyHeard.span.apply(refined: "there.", to: "Hi") == "Hi there.")

        var editedEmptyHeard = makeSpan(base: "Hi", heard: "")
        #expect(editedEmptyHeard.span.apply(refined: "there.", to: "Hiya") == nil)
    }

    @Test func onlyAudioUsesTheFullRefinementBudget() {
        #expect(DictationRefinementBudget.sendTimeout(floor: .seconds(4), audioSeconds: 1,
                                                      hasWords: false) == nil)
        #expect(DictationRefinementBudget.sendTimeout(floor: .seconds(4), audioSeconds: 1,
                                                      hasWords: true) == DictationRefinementBudget.timeout(floor: .seconds(4), audioSeconds: 1))
    }

    @Test func failedRefinementNeedsRetryOnlyWithoutRecognizedWords() {
        let empty = makeSpan(base: "typed", heard: "").span
        let heard = makeSpan(base: "", heard: "words").span
        #expect(empty.needsRetry(refined: nil))
        #expect(!empty.needsRetry(refined: ""))
        #expect(!empty.needsRetry(refined: "  "))
        #expect(!empty.needsRetry(refined: "words"))
        #expect(!heard.needsRetry(refined: nil))
    }

    // MARK: - APIClient.transcribe (multipart body shape, timeout, refusals)

    @Test func transcribeSendsMultipartWavWithLanguageAndOptionalInstance() async throws {
        var clip = DictationClip()
        clip.append([Float](repeating: 0.25, count: 3_200))
        let wav = try #require(clip.wavData())

        let server = StubServer { _ in
            .json(200, #"{"text": "Ricordami il deploy.", "engine": "whisper-large-v3-turbo"}"#)
        }
        let text = try await server.client.transcribe(clip: wav, language: .it, instance: "wisp")
        #expect(text == "Ricordami il deploy.")

        let request = try #require(server.requests.first)
        #expect(request.method == "POST")
        #expect(request.path == "/app/v1/transcribe")
        #expect(request.header("Authorization") == "Bearer 8c1f4e2a9b07d3e5.s3cret")
        let contentType = try #require(request.header("Content-Type"))
        #expect(contentType.hasPrefix("multipart/form-data; boundary="))
        let form = try ParsedMultipart(body: request.body, contentType: contentType)
        #expect(form.field("language") == "it")
        #expect(form.field("instance") == "wisp")
        let files = form.parts.filter { $0.filename != nil }
        #expect(files.count == 1)
        let file = try #require(files.first)
        #expect(file.name == "audio")
        #expect(file.filename == "clip.wav")
        #expect(file.contentType == "audio/wav")
        #expect(file.data == wav)
    }

    @Test func transcribeTimeoutGrowsWithAudioDuration() async throws {
        let server = StubServer { _ in .json(200, #"{"text": "Hello."}"#) }
        for seconds in [1, 47] {
            var clip = DictationClip()
            clip.append(int16: [Int16](repeating: 0, count: DictationClip.sampleRate * seconds))
            let wav = try #require(clip.wavData())
            _ = try await server.client.transcribe(clip: wav, language: .en)
        }
        let requests = server.requests
        let short = try #require(requests.first?.timeout)
        let long = try #require(requests.dropFirst().first?.timeout)
        #expect(abs(short - 25.35) < 0.001)
        #expect(abs(long - 41.45) < 0.001)
    }

    @Test func transcribeOmitsNilInstanceAndSurfaces422And503Refusals() async throws {
        var clip = DictationClip()
        clip.append([Float](repeating: 0.1, count: 3_200))
        let wav = try #require(clip.wavData())

        let server = StubServer { _ in
            .json(200, #"{"text": "Hello.", "engine": "whisper-large-v3-turbo"}"#)
        }
        let text = try await server.client.transcribe(clip: wav, language: .en, instance: nil)
        #expect(text == "Hello.")
        let request = try #require(server.requests.first)
        let form = try ParsedMultipart(body: request.body, contentType: try #require(request.header("Content-Type")))
        #expect(form.field("language") == "en")
        #expect(form.field("instance") == nil)

        for status in [422, 503] {
            server.setAnswer { _ in
                .json(status, #"{"error": {"code": "refused", "message": "not available"}}"#)
            }
            let error = await #expect(throws: APIError.self) {
                _ = try await server.client.transcribe(clip: wav, language: .en, instance: "wisp")
            }
            #expect(error?.status == status)
        }
    }

    @Test func warmTranscriptionPostsEmptyBodyAndSwallowsErrors() async throws {
        let server = StubServer { _ in .json(202, #"{"warming": true}"#) }
        await server.client.warmTranscription()

        let request = try #require(server.requests.first)
        #expect(request.method == "POST")
        #expect(request.path == "/app/v1/transcribe/warm")
        #expect(request.header("Authorization") == "Bearer 8c1f4e2a9b07d3e5.s3cret")
        #expect(request.body.isEmpty)

        // Errors (e.g. older server 404 or offline) are swallowed silently.
        server.setAnswer { _ in .json(404, #"{"error": {"code": "not_found", "message": "unknown"}}"#) }
        await server.client.warmTranscription()
        server.setAnswer { _ in throw StubServer.NetworkDown() }
        await server.client.warmTranscription()
        #expect(server.requests.count == 3)
    }

    // MARK: - PendingDictationSend (Composer Send while dictating or refining)

    @Test func pendingSendWaitsWhileListeningAppliesRefinedTextThenSendsOnce() throws {
        var span = makeSpan(base: "", heard: "ricordami domani")
        var pending = PendingDictationSend()

        #expect(!pending.isWaiting)
        #expect(pending.requestSend(.now, dictationPhase: .listening, refinementEnabled: true)
                == .stopWithRefinementAndWait(.now))
        #expect(pending.isWaiting)

        // Duplicate send presses while waiting are ignored.
        #expect(pending.requestSend(.now, dictationPhase: .refining, refinementEnabled: true) == .ignore)
        #expect(pending.requestSend(.queue, dictationPhase: .refining, refinementEnabled: true) == .ignore)

        // Server returns the full phrase including the trailing words Apple missed.
        let applied = span.span.apply(refined: "Ricordami domani alle nove.", to: span.text)
        let refined = try #require(applied)
        #expect(refined == "Ricordami domani alle nove.")

        #expect(pending.refinementFinished() == .sendNow(.now))
        #expect(!pending.isWaiting)
        // Late completions or timeouts never trigger a second send.
        #expect(pending.refinementFinished() == .ignore)
        #expect(pending.timedOut() == .ignore)
    }

    @Test func pendingSendWaitsWhileAlreadyRefiningAndPreservesSendMode() {
        var pending = PendingDictationSend()
        #expect(pending.requestSend(.queue, dictationPhase: .refining, refinementEnabled: true)
                == .waitForRefinement(.queue))
        #expect(pending.isWaiting)
        #expect(pending.refinementFinished() == .sendNow(.queue))
        #expect(!pending.isWaiting)
    }

    @Test func pendingSendTimesOutAndSendsCurrentTextWithoutDoubleSending() {
        var pending = PendingDictationSend()
        #expect(pending.requestSend(.background, dictationPhase: .listening, refinementEnabled: true)
                == .stopWithRefinementAndWait(.background))
        #expect(pending.isWaiting)

        // Server is slow or offline: timeout sends whatever text is currently in the draft.
        #expect(pending.timedOut() == .sendNow(.background))
        #expect(!pending.isWaiting)
        #expect(pending.refinementFinished() == .ignore)
    }

    @Test func pendingSendIsImmediateWhenRefinementIsOffOrDictationIsIdle() {
        var pending = PendingDictationSend()
        #expect(pending.requestSend(.now, dictationPhase: .listening, refinementEnabled: false)
                == .sendImmediately(.now))
        #expect(!pending.isWaiting)

        #expect(pending.requestSend(.queue, dictationPhase: .refining, refinementEnabled: false)
                == .sendImmediately(.queue))
        #expect(!pending.isWaiting)

        #expect(pending.requestSend(.now, dictationPhase: .idle, refinementEnabled: true)
                == .sendImmediately(.now))
        #expect(!pending.isWaiting)
    }
}
