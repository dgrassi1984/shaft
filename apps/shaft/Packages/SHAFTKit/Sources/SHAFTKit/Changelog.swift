import Foundation

/// `GET /app/v1/changelog` (docs/app-api.md §19): What's new, the release notes of the server's last tags, newest first.
public struct ChangelogResponse: Codable, Sendable, Equatable {
    public var releases: [ChangelogRelease]

    public init(releases: [ChangelogRelease]) {
        self.releases = releases
    }
}

/// One release: its tag (`v0.112.0`), the tag's day (`YYYY-MM-DD`), its summary (`""` when the tag has none), its notes
/// in Markdown, and whether the server answering runs it.
public struct ChangelogRelease: Codable, Sendable, Equatable, Identifiable {
    public var tag: String
    public var date: String
    public var title: String
    public var body: String
    public var running: Bool

    public var id: String { tag }

    public init(tag: String, date: String, title: String = "", body: String, running: Bool) {
        self.tag = tag
        self.date = date
        self.title = title
        self.body = body
        self.running = running
    }

    /// The tag's day as the device writes dates (`3 Dec 2026`); the raw text when it is not a `YYYY-MM-DD` day.
    public var shownDate: String {
        guard let day = try? Date.ISO8601FormatStyle().year().month().day().parse(date) else { return date }
        return day.formatted(Date.FormatStyle(date: .abbreviated, time: .omitted, timeZone: TimeZone(identifier: "UTC")!))
    }
}
