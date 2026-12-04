import Foundation

/// A meeting on the operator's calendars that starts soon or has just started (docs/app-api.md §20.7): what the Mac
/// app's prompt to record names.
public struct UpcomingMeeting: Decodable, Sendable, Equatable, Identifiable {
    /// The same event wherever it shows (on two calendars, or moved): what the prompt is asked once for.
    public let key: String
    public let title: String
    public let start: Date
    public let end: Date
    /// The Google account whose calendar holds it.
    public let account: String
    /// The link to join it (Meet, Zoom, Teams, Webex) as the server found it on the event, `join_url`; nil for none.
    public let joinUrl: String?
    public var id: String { key }

    public init(key: String, title: String, start: Date, end: Date, account: String, joinUrl: String? = nil) {
        self.key = key
        self.title = title
        self.start = start
        self.end = end
        self.account = account
        self.joinUrl = joinUrl
    }

    /// The join link when it is a well-formed https URL with a host, the only kind the panel opens.
    public var joinURL: URL? {
        guard let joinUrl, let url = URL(string: joinUrl), url.scheme?.lowercased() == "https",
              let host = url.host(), !host.isEmpty else { return nil }
        return url
    }
}

struct UpcomingMeetingsResponse: Decodable { let events: [UpcomingMeeting] }

public extension APIClient {
    /// The operator's relevant calendar meetings that start in the next half hour or started in the last quarter.
    func upcomingMeetings() async throws -> [UpcomingMeeting] {
        let result: UpcomingMeetingsResponse = try await get("/app/v1/meetings/upcoming")
        return result.events
    }
}

/// When the Mac app suggests recording a meeting: a calendar meeting about to start, or a call app taking the
/// microphone. Pure rules, so they are tested apart from the timers and Core Audio that feed them.
public enum MeetingPromptRules {
    /// How long before its start a calendar meeting is suggested, and how long after its start it still is.
    public static let lead: TimeInterval = 60
    public static let late: TimeInterval = 10 * 60

    /// The calendar meeting to suggest at `now`: the earliest one in its window that was not suggested before.
    public static func due(_ events: [UpcomingMeeting], at now: Date, asked: Set<String>) -> UpcomingMeeting? {
        events
            .filter { !asked.contains($0.key) && now >= $0.start.addingTimeInterval(-lead)
                && now < min($0.end, $0.start.addingTimeInterval(late)) }
            .min { $0.start < $1.start }
    }

    /// Whether a suggestion for `event` still holds at `now` (it leaves the screen once it does not).
    public static func stillDue(_ event: UpcomingMeeting, at now: Date) -> Bool {
        now < min(event.end, event.start.addingTimeInterval(late))
    }

    /// The calendar meetings an answer at `now` (Record or Not Now, to either suggestion) also answers: those whose
    /// suggestion is under way or starts within five minutes, likely the meeting the call is. A later one is still asked.
    public static func answeredWith(_ events: [UpcomingMeeting], at now: Date) -> [UpcomingMeeting] {
        events.filter { $0.start.timeIntervalSince(now) <= 5 * 60 + lead && stillDue($0, at: now) }
    }

    /// Keys asked within the last two days: what is kept of the suggestions made, so each is made once.
    public static func pruned(_ asked: [String: Date], at now: Date) -> [String: Date] {
        asked.filter { now.timeIntervalSince($0.value) < 2 * 86_400 }
    }
}

/// An app that holds the microphone for calls.
public struct CallApp: Equatable, Sendable {
    public let name: String
    /// A browser holds the microphone for much else (dictation, a voice assistant): it must hold it longer.
    public let browser: Bool

    /// The call app a process with this bundle ID belongs to, nil for any other (a dictation app, the system).
    /// Helpers match by prefix: Chrome's audio is taken by com.google.Chrome.helper, Teams' by its own helpers.
    public static func of(bundleID: String) -> CallApp? {
        let id = bundleID.lowercased()
        for (prefix, app) in known where id == prefix || id.hasPrefix(prefix + ".") {
            return app
        }
        return nil
    }

    static let known: [(String, CallApp)] = [
        ("us.zoom.xos", CallApp(name: "Zoom", browser: false)),
        ("com.microsoft.teams2", CallApp(name: "Microsoft Teams", browser: false)),
        ("com.microsoft.teams", CallApp(name: "Microsoft Teams", browser: false)),
        ("com.cisco.webexmeetingsapp", CallApp(name: "Webex", browser: false)),
        ("com.webex.meetingmanager", CallApp(name: "Webex", browser: false)),
        ("com.apple.facetime", CallApp(name: "FaceTime", browser: false)),
        ("com.apple.avconferenced", CallApp(name: "FaceTime", browser: false)),
        ("com.tinyspeck.slackmacgap", CallApp(name: "Slack", browser: false)),
        ("com.hnc.discord", CallApp(name: "Discord", browser: false)),
        ("net.whatsapp.whatsapp", CallApp(name: "WhatsApp", browser: false)),
        ("desktop.whatsapp", CallApp(name: "WhatsApp", browser: false)),
        ("com.skype.skype", CallApp(name: "Skype", browser: false)),
        ("org.whispersystems.signal-desktop", CallApp(name: "Signal", browser: false)),
        ("ru.keepcoder.telegram", CallApp(name: "Telegram", browser: false)),
        ("com.google.chrome", CallApp(name: "Chrome", browser: true)),
        ("com.apple.safari", CallApp(name: "Safari", browser: true)),
        ("com.apple.webkit.gpu", CallApp(name: "Safari", browser: true)),
        ("company.thebrowser.browser", CallApp(name: "Arc", browser: true)),
        ("com.vivaldi.vivaldi", CallApp(name: "Vivaldi", browser: true)),
        ("com.microsoft.edgemac", CallApp(name: "Edge", browser: true)),
        ("org.mozilla.firefox", CallApp(name: "Firefox", browser: true)),
        ("com.brave.browser", CallApp(name: "Brave", browser: true)),
    ]
}

/// Follows which call apps hold the microphone, sample by sample, and says once per call when one has held it long
/// enough to be a call: 5 s for a call app, 30 s for a browser. A call ends when no call app has held the microphone
/// for 30 s; the next one is suggested again.
public struct CallWatch: Sendable {
    public static let appHold: TimeInterval = 5
    public static let browserHold: TimeInterval = 30
    public static let gap: TimeInterval = 30

    /// Since when each app (by name) holds the microphone.
    private var since: [String: Date] = [:]
    private var lastHeld: Date?
    /// The call under way was suggested (or recorded): not again until it ends.
    public private(set) var inCall = false

    public init() {}

    /// The apps holding the microphone at `now`; the app to suggest recording for, once per call.
    public mutating func sample(_ apps: [CallApp], at now: Date) -> CallApp? {
        let names = Set(apps.map(\.name))
        since = since.filter { names.contains($0.key) }
        for app in apps where since[app.name] == nil { since[app.name] = now }
        // The gap is measured from the last sample that held the microphone, before this one counts: after a long
        // pause in sampling, a call held now is a new one.
        if inCall, let lastHeld, now.timeIntervalSince(lastHeld) >= Self.gap {
            inCall = false
            self.lastHeld = nil
            since = [:]
            for app in apps { since[app.name] = now }
        }
        if !apps.isEmpty { lastHeld = now }
        if inCall { return nil }
        let ready = apps.first { app in
            guard let start = since[app.name] else { return false }
            return now.timeIntervalSince(start) >= (app.browser ? Self.browserHold : Self.appHold)
        }
        if ready != nil { inCall = true }
        return ready
    }

    /// The call under way counts as suggested: when a recording started some other way, or a calendar suggestion was
    /// just answered for the same meeting.
    public mutating func markInCall(at now: Date) {
        inCall = true
        lastHeld = now
    }
}
