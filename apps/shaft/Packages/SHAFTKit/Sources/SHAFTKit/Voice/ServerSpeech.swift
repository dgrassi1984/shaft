import AVFoundation
import Foundation

// Voices the SHAFT server generates (§6.3 of docs/app-api.md): better than the system's in Italian, the same on every
// device, and played here as they are generated.

/// One of the server's voices, spoken through `client`.
public struct ServerSpeech: Sendable {
    let client: APIClient
    let voice: String

    /// Nil for a voice of this device.
    public init?(client: APIClient?, voice: String?) {
        guard let client, let voice, Self.isServerVoice(voice) else { return nil }
        self.client = client
        self.voice = voice
    }

    public static func isServerVoice(_ identifier: String) -> Bool { identifier.hasPrefix("server:") }

    /// How long a sentence waits for the server's first audio before this device's voice says it instead. The same on
    /// every device and in every mode (voice mode, CarPlay, read aloud, Co-work), so the instance sounds the same on the
    /// iPhone as on the Mac: a server slowed by a loaded Mac (Pocket runs on the CPU) once made the iPhone's voice mode,
    /// at 2.5 s, speak most sentences in an Apple voice while the Mac, at 6 s, still waited for the instance's. A
    /// server that refuses or fails is not waited for.
    public static let patience: TimeInterval = 20

    /// A piece of speech: 16-bit mono samples, little-endian.
    struct Piece: Sendable {
        var samples: Data
        var sampleRate: Double

        /// The samples as the player takes them; nil for none.
        var buffer: AVAudioPCMBuffer? {
            let count = samples.count / 2
            guard count > 0, let format = AVAudioFormat(standardFormatWithSampleRate: sampleRate, channels: 1),
                  let buffer = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: AVAudioFrameCount(count)),
                  let out = buffer.floatChannelData?[0] else { return nil }
            buffer.frameLength = AVAudioFrameCount(count)
            samples.withUnsafeBytes { raw in
                for i in 0..<count {
                    out[i] = Float(Int16(littleEndian: raw.loadUnaligned(fromByteOffset: i * 2, as: Int16.self))) / 32768
                }
            }
            return buffer
        }
    }

    /// `text` spoken, in pieces of a tenth of a second as the server makes them. Ends with the speech; throws
    /// `APIError` when the server refuses, fails or cannot be reached.
    func speak(_ text: String) -> AsyncThrowingStream<Piece, Error> {
        AsyncThrowingStream { continuation in
            let task = Task {
                do {
                    try await client.pourSpeech(voice: voice, text: text) { continuation.yield($0) }
                    continuation.finish()
                } catch {
                    continuation.finish(throwing: error)
                }
            }
            continuation.onTermination = { _ in task.cancel() }
        }
    }
}

extension APIClient {
    fileprivate func pourSpeech(voice: String, text: String, yield: (ServerSpeech.Piece) -> Void) async throws {
        let path = "/app/v1/speech"
        var request = makeRequest("POST", path)
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue("audio/pcm", forHTTPHeaderField: "Accept")
        request.httpBody = try JSONEncoder().encode(["voice": voice, "text": text])
        do {
            let (bytes, response) = try await session.bytes(for: request,
                                                            delegate: OriginRedirectDelegate(origin: request.url!))
            guard let http = response as? HTTPURLResponse else {
                throw APIError.decoding(path: path, message: "not an HTTP response")
            }
            var piece = Data()
            guard (200..<300).contains(http.statusCode) else {
                for try await byte in bytes {
                    piece.append(byte)
                    if piece.count >= 64 * 1024 { break }
                }
                throw Self.statusError(http.statusCode, body: piece)
            }
            guard let rate = http.value(forHTTPHeaderField: "X-Shaft-Sample-Rate").flatMap(Double.init), rate > 0 else {
                throw APIError.decoding(path: path, message: "no sample rate")
            }
            let size = Int(rate / 10) * 2
            piece.reserveCapacity(size)
            for try await byte in bytes {
                piece.append(byte)
                if piece.count == size {
                    yield(ServerSpeech.Piece(samples: piece, sampleRate: rate))
                    piece.removeAll(keepingCapacity: true)
                }
            }
            if !piece.isEmpty { yield(ServerSpeech.Piece(samples: piece, sampleRate: rate)) }
        } catch let error as APIError {
            throw error
        } catch {
            guard let apiError = APIError.from(error), !Task.isCancelled else { throw CancellationError() }
            throw apiError
        }
    }
}
