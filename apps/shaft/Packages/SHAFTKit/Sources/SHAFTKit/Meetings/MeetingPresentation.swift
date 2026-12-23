import Foundation

public enum MeetingStatus: CaseIterable, Sendable, Hashable {
    case failed, sending, waiting, transcribing, needsAccount, unnamedVoices, ready

    public init?(_ meeting: Meeting) {
        switch meeting.state {
        case "failed": self = .failed
        case "uploading": self = .sending
        case "queued": self = .waiting
        case "processing": self = .transcribing
        case "ready" where meeting.needsAccount: self = .needsAccount
        case "ready" where meeting.namesLeft == true: self = .ready
        case "ready":
            guard let count = meeting.unnamedSpeakers, count >= 0 else { return nil }
            self = count > 0 ? .unnamedVoices : .ready
        default: return nil
        }
    }

    public var symbol: String {
        switch self {
        case .failed: "exclamationmark.circle.fill"
        case .sending: "arrow.up.circle"
        case .waiting: "hourglass"
        case .transcribing: "waveform"
        case .needsAccount: "tray.and.arrow.down.fill"
        case .unnamedVoices: "person.crop.circle.badge.questionmark"
        case .ready: "checkmark.circle"
        }
    }

    public var label: String {
        switch self {
        case .failed: "Failed"
        case .sending: "Sending"
        case .waiting: "Waiting to be transcribed"
        case .transcribing: "Transcribing"
        case .needsAccount: "Needs an account"
        case .unnamedVoices: "Voices to name"
        case .ready: "Ready"
        }
    }

    public var explanation: String {
        switch self {
        case .failed: "The meeting could not be processed."
        case .sending: "The recording is uploading to the server."
        case .waiting: "The recording is in the transcription queue."
        case .transcribing: "Listen is processing the recording."
        case .needsAccount: "Choose an account to file the meeting under."
        case .unnamedVoices: "The transcript has speakers without names."
        case .ready: "The meeting is filed and no voice is waiting for a name."
        }
    }
}

/// How the meetings screens arrange what the server sends: the list by day, a transcript by turns of speech, and the
/// short durations both show. Pure, so the arrangement is tested here rather than read off a screenshot.
public enum MeetingPresentation {
    public static func voicesToName(_ count: Int) -> String {
        count == 1 ? "1 voice to name" : "\(count) voices to name"
    }

    public static func voicesToName(_ meeting: Meeting) -> String? {
        guard meeting.state == "ready", meeting.namesLeft != true,
              let count = meeting.unnamedSpeakers, count > 0 else { return nil }
        return voicesToName(count)
    }

    public static func speakerSummary(unnamed: Int, namesLeft: Bool) -> String {
        if unnamed == 0 { return "All named" }
        return namesLeft ? "\(unnamed) left unnamed" : "\(unnamed) unnamed"
    }

    public static func transcriptionLabel(_ progress: Meeting.Progress?) -> String {
        guard let progress else { return "Transcribing…" }
        return "Transcribing… \(transcriptionPercent(progress.fraction))%"
    }

    public static func transcriptionPercent(_ fraction: Double) -> Int {
        wholePercent(fraction, maximum: 99)
    }

    public static func uploadPercentText(_ fraction: Double) -> String {
        "\(wholePercent(fraction, maximum: 100))%"
    }

    private static func wholePercent(_ fraction: Double, maximum: Double) -> Int {
        let nearest = Int(min(maximum, max(0, (fraction * 100).rounded())))
        // Compare in fractions so rounding error in the multiplication cannot cross a whole-percent boundary.
        return fraction < Double(nearest) / 100 ? max(0, nearest - 1) : nearest
    }

    public static func transcriptionETA(_ seconds: Int?, abbreviated: Bool = true) -> String? {
        guard let seconds else { return nil }
        if seconds < 60 { return "less than a minute left" }
        let minutes = Int((Double(seconds) / 60).rounded())
        let unit = abbreviated ? "min" : (minutes == 1 ? "minute" : "minutes")
        return "about \(minutes) \(unit) left"
    }

    public static func transcriptionStage(_ stage: String) -> String {
        switch stage {
        case "decoding": "Decoding the audio"
        case "speakers": "Finding who speaks"
        case "transcribing": "Writing down the words"
        case "finishing": "Matching words to speakers"
        default: "Processing the recording"
        }
    }

    /// An age the list offers to delete meetings older than: `value` units of `component` ("Older Than 3 Months").
    public struct DeleteAge: Sendable, Hashable {
        public let component: Calendar.Component
        public let value: Int
        public let label: String
    }

    /// The age options in the Delete Old Meetings menu, in display order.
    public static let deleteAges: [DeleteAge] = [
        .init(component: .weekOfYear, value: 1, label: "Older Than a Week"),
        .init(component: .month, value: 1, label: "Older Than a Month"),
        .init(component: .month, value: 3, label: "Older Than 3 Months"),
        .init(component: .month, value: 6, label: "Older Than 6 Months"),
        .init(component: .month, value: 12, label: "Older Than a Year"),
    ]

    /// The meetings started more than `age` before `now` that are done (ready or failed): one still recording,
    /// uploading or being transcribed is never swept up with the old ones.
    public static func olderThan(_ age: DeleteAge, _ meetings: [Meeting], now: Date = .now,
                                 calendar: Calendar = .current) -> [Meeting] {
        guard let cutoff = calendar.date(byAdding: age.component, value: -age.value, to: now) else { return [] }
        return meetings.filter { $0.started < cutoff && ["ready", "failed"].contains($0.state) }
    }

    /// A titled list section. Meetings keep the order they came in (newest first).
    public struct DaySection: Equatable, Sendable {
        public let title: String
        public let meetings: [Meeting]
    }

    /// Put meetings that need the operator first, matching the sidebar marks.
    public static func sections(_ meetings: [Meeting], now: Date = .now,
                                calendar: Calendar = .current) -> [DaySection] {
        var inProgress: [Meeting] = []
        var toFile: [Meeting] = []
        var remaining: [Meeting] = []
        for meeting in meetings {
            if meeting.state != "ready", meeting.state != "failed" {
                inProgress.append(meeting)
            } else if meeting.needsAccount {
                toFile.append(meeting)
            } else {
                remaining.append(meeting)
            }
        }
        var sections: [DaySection] = []
        if !inProgress.isEmpty { sections.append(DaySection(title: "In Progress", meetings: inProgress)) }
        if !toFile.isEmpty { sections.append(DaySection(title: "To File", meetings: toFile)) }
        return sections + daySections(remaining, now: now, calendar: calendar)
    }

    /// Group by day or month, in the order each section first appears.
    public static func daySections(_ meetings: [Meeting], now: Date = .now,
                                   calendar: Calendar = .current) -> [DaySection] {
        var order: [String] = []
        var rows: [String: [Meeting]] = [:]
        let today = calendar.startOfDay(for: now)
        let yesterday = calendar.date(byAdding: .day, value: -1, to: today) ?? today
        let weekStart = calendar.date(byAdding: .day, value: -6, to: today) ?? today
        for meeting in meetings {
            let day = calendar.startOfDay(for: meeting.started)
            let title: String
            if day >= today {
                title = "Today"
            } else if day >= yesterday {
                title = "Yesterday"
            } else if day >= weekStart {
                title = "This Week"
            } else {
                title = meeting.started.formatted(.dateTime.month(.wide).year().locale(calendar.locale ?? .current))
            }
            if rows[title] == nil { order.append(title) }
            rows[title, default: []].append(meeting)
        }
        return order.map { DaySection(title: $0, meetings: rows[$0] ?? []) }
    }

    /// One block of the transcript: consecutive segments of one speaker joined into a turn, or a gap in the recording.
    public enum TranscriptItem: Equatable, Sendable {
        case turn(speaker: String, start: Double, text: String)
        case gap(MeetingTranscript.Gap)

        public var start: Double {
            switch self {
            case .turn(_, let start, _): start
            case .gap(let gap): gap.start
            }
        }
    }

    /// A pause this long between two segments of the same speaker starts a new turn.
    public static let turnPause: Double = 30

    /// Segments (in time order) grouped into turns of speech, with the recording's gaps between them. A gap or a long
    /// pause ends a turn even when the same voice goes on.
    public static func transcriptItems(_ segments: [MeetingTranscript.Segment],
                                       gaps: [MeetingTranscript.Gap]) -> [TranscriptItem] {
        var items: [TranscriptItem] = []
        var pendingGaps = gaps.sorted { $0.start < $1.start }[...]
        var speaker: String?
        var start = 0.0
        var end = 0.0
        var texts: [String] = []

        func closeTurn() {
            if let speaker, !texts.isEmpty { items.append(.turn(speaker: speaker, start: start, text: texts.joined(separator: " "))) }
            speaker = nil
            texts = []
        }
        for segment in segments.sorted(by: { $0.start < $1.start }) {
            var gapped = false
            while let gap = pendingGaps.first, gap.start <= segment.start {
                closeTurn()
                items.append(.gap(gap))
                pendingGaps.removeFirst()
                gapped = true
            }
            let text = segment.text.trimmingCharacters(in: .whitespacesAndNewlines)
            if text.isEmpty { continue }
            if gapped || speaker != segment.speaker || segment.start - end > turnPause {
                closeTurn()
                speaker = segment.speaker
                start = segment.start
            }
            texts.append(text)
            end = segment.end
        }
        closeTurn()
        items.append(contentsOf: pendingGaps.map(TranscriptItem.gap))
        return items
    }

    /// A length to read at a glance: "16 s", "42 min", "1 h 05 min".
    public static func duration(_ seconds: Double) -> String {
        let total = max(0, Int(seconds.rounded()))
        if total < 60 { return "\(total) s" }
        let minutes = (total + 30) / 60
        if minutes < 60 { return "\(minutes) min" }
        return String(format: "%ld h %02ld min", minutes / 60, minutes % 60)
    }

    /// A position in the recording: "0:08", "12:34", "1:02:15".
    public static func clock(_ seconds: Double) -> String {
        let value = max(0, Int(seconds.rounded(.towardZero)))
        if value >= 3600 { return String(format: "%ld:%02ld:%02ld", value / 3600, value / 60 % 60, value % 60) }
        return String(format: "%ld:%02ld", value / 60, value % 60)
    }

    /// Plain filename for a downloaded transcript: `"<title> <yyyy-MM-dd>.txt"`, with `/` and `:` replaced, no
    /// leading dot (a hidden file) and the title cut to 200 characters (a volume takes 255 bytes at most).
    public static func transcriptFilename(title: String, started: Date, timeZone: TimeZone = .current) -> String {
        let cleaned = String(title.replacingOccurrences(of: "/", with: "-").replacingOccurrences(of: ":", with: "-")
            .split(whereSeparator: \.isNewline).joined(separator: " ")
            .trimmingCharacters(in: .whitespaces).drop(while: { $0 == "." }).prefix(200))
            .trimmingCharacters(in: .whitespaces)
        let base = cleaned.isEmpty ? "Untitled meeting" : cleaned
        let date = DateFormatter()
        date.locale = Locale(identifier: "en_US_POSIX")
        date.timeZone = timeZone
        date.dateFormat = "yyyy-MM-dd"
        return "\(base) \(date.string(from: started)).txt"
    }
}
