import Foundation

/// What happened to the microphone of the recording under way that the operator, in a call, would not see in SHAFT.
enum MeetingMicrophoneAlert: Equatable {
    /// SHAFT moved to another microphone by itself.
    case switched(to: String, why: String)
    /// Nothing is being recorded: no microphone could be started.
    case paused(String)
    /// The microphone sends digital silence: muted, or broken. Only the operator knows which, so nothing is changed.
    case silent(String)
    /// A microphone just chosen could not be used.
    case refused(String)

    var headline: String {
        switch self {
        case .switched(let to, _): "Now recording from \(to)"
        case .paused: "Recording is paused"
        case .silent(let name): "\(name) is silent"
        case .refused: "The microphone you chose is not in use"
        }
    }

    var detail: String {
        switch self {
        case .switched(_, let why): "\(why) The recording goes on."
        case .paused(let message), .refused(let message): message
        case .silent: "It has sent no sound at all for 30 seconds. If you did not mute it, choose another microphone. The recording goes on."
        }
    }

    /// Good news leaves by itself; a problem stays until it is over or answered.
    var staysFor: Duration? { if case .switched = self { .seconds(20) } else { nil } }
}

/// Which alert is up. A paused recording comes first: it is never hidden by a change of microphone, which is told once
/// audio arrives again.
struct MeetingMicrophoneAlerts {
    private(set) var shown: MeetingMicrophoneAlert?
    private var paused: String?
    private var refusal: String?
    private var held: MeetingMicrophoneAlert?       // a change made while paused

    /// Nothing is being recorded, and why; nil: audio arrives again.
    mutating func pause(_ message: String?) {
        paused = message
        if message != nil { return showPause() }
        if case .paused = shown { shown = refusal.map { .refused($0) } }
        shown = shown ?? held
        held = nil
    }

    private mutating func showPause() {
        if let paused { shown = .paused([refusal, paused].compactMap(\.self).joined(separator: " ")) }
    }

    /// SHAFT moved to another microphone by itself.
    mutating func switched(to name: String, why: String) {
        let alert = MeetingMicrophoneAlert.switched(to: name, why: why)
        if paused == nil { shown = alert } else { held = alert }
    }

    /// The recording is on the operator's choice: shown where the microphone is named. A refusal said just before stays.
    mutating func chosen() {
        held = nil
        switch shown {
        case .switched, .silent: shown = nil
        case .paused, .refused, nil: break
        }
    }

    /// A choice could not be used, and why; nil: that is over. While paused it is said with the pause, never instead.
    mutating func refuse(_ message: String?) {
        refusal = message
        if paused != nil {
            if message != nil || shown != nil { showPause() }
        } else if let message { shown = .refused(message) }
        else if case .refused = shown { shown = nil }
    }

    /// The microphone in use sends only silence; nil: it no longer does.
    mutating func silent(_ name: String?) {
        if let name { if paused == nil { shown = .silent(name) } }
        else if case .silent = shown { shown = nil }
    }

    /// OK: true when the recording is still paused, to be said again later (`remind`).
    mutating func dismiss() -> Bool {
        shown = nil
        refusal = nil
        return paused != nil
    }

    mutating func remind() {
        if shown == nil { showPause() }
    }

    #if DEBUG
    /// For the dev driver's drawing checks.
    mutating func pin(_ alert: MeetingMicrophoneAlert?) { shown = alert }
    #endif
}
