import AVFoundation
import Foundation

/// The voice's audio at one moment, as numbers and system settings: added to every row of the voice log (§6.6). Nothing
/// here is a word or a sound. Nil where the system does not say, or where there is no real microphone.
public struct VoiceAudioState: Sendable, Equatable, Encodable {
    /// The app that measured it: version and build.
    public var app = AppVersion.label(info: Bundle.main.infoDictionary)
    /// Echo cancellation is on and not bypassed, as read back from the audio engine.
    public var cancelling: Bool?
    /// The system's automatic gain on the microphone.
    public var agc: Bool?
    /// The audio session's mode, and the microphone mode in Control Center.
    public var mode: String?
    public var mic_mode: String?
    /// How often the engine ran again after a change, and how often echo cancellation had to be turned on again.
    public var restarts: Int?
    public var repairs: Int?
    /// How long speech had been playing without a silence, and since it last went on after being held.
    public var playing_s: Double?
    public var resumed_s: Double?
    /// `EchoMeter`: the share of the microphone the playback explains, its loudness against the playback, its delay, and
    /// the playback's own level.
    public var echo_share: Double?
    public var echo_db: Double?
    public var echo_lag_s: Double?
    public var play_db: Double?

    public init() {}
}

/// A row of the voice log that is about the audio itself: it began or changed, or an answer was said to its end.
public struct VoiceAudioRow: Sendable, Equatable, Encodable {
    public enum Why: String, Sendable, Encodable {
        case start, restart, route, interruption, reset, repair, spoken, trial
    }

    public private(set) var kind = "audio"
    public var why: Why
    public var at_s: Double
    public var route: String?
    public var volume: Double?
    /// `spoken`, `trial`: over the whole of it, how many readings there were, and the highest (`echo_share` is their mean).
    public var looks: Int?
    public var echo_max: Double?
    /// `trial`: the step, the words heard, how many of them it had said itself, how many it said, and whether "wait" was heard.
    public var step: String?
    public var words: Int?
    public var matched: Int?
    public var of: Int?
    public var waited: Bool?
    /// `trial`, step "clicks": whether you heard clicks or gaps in the voice.
    public var clicks: Bool?

    public init(why: Why, at: TimeInterval = VoiceClock.now()) {
        self.why = why
        at_s = at
        route = VoiceAudioGraph.routeName
        volume = VoiceAudioGraph.playbackVolume
    }
}

/// One row as it is sent: what was heard, or what the audio did, each with the audio's state then.
public struct VoiceLogRow: Sendable, Equatable, Encodable {
    public enum Event: Sendable, Equatable {
        case sound(VoiceSoundRow)
        case audio(VoiceAudioRow)
    }

    public var event: Event
    public var state: VoiceAudioState

    public init(_ event: Event, state: VoiceAudioState?) {
        self.event = event
        self.state = state ?? VoiceAudioState()
    }

    /// The fields of both, side by side: they share no name.
    public func encode(to encoder: any Encoder) throws {
        switch event {
        case .sound(let row): try row.encode(to: encoder)
        case .audio(let row): try row.encode(to: encoder)
        }
        try state.encode(to: encoder)
    }
}
