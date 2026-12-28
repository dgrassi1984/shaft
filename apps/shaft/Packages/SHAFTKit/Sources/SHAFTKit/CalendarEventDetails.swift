import Foundation

/// Links of an event, written by whoever sent it.
public enum CalendarLink {
    /// The address as a link when it is https with a host and no user name or password, else nil.
    public static func web(_ text: String?) -> URL? {
        guard let raw = text?.trimmingCharacters(in: .whitespacesAndNewlines),
              !raw.isEmpty,
              !raw.contains("\\"),
              let components = URLComponents(string: raw),
              components.scheme?.lowercased() == "https",
              let host = components.host, !host.isEmpty,
              components.user == nil, components.password == nil,
              let url = components.url,
              url.user(percentEncoded: true) == nil,
              url.password(percentEncoded: true) == nil else {
            return nil
        }
        return url
    }

    /// What the reader sees of it: the real host, then the path, still percent-encoded so nothing hidden in it can
    /// change how the line reads; never the query, where a passcode is.
    public static func text(_ url: URL) -> String {
        let host = TextLinks.label(for: url)
        let path = url.path(percentEncoded: true)
        guard !path.isEmpty, path != "/" else { return host }
        return path.hasPrefix("/") ? host + path : "\(host)/\(path)"
    }
}

public struct CalendarFile: Identifiable, Equatable, Hashable, Sendable {
    public let title: String
    public let url: URL
    public var id: String { "\(url.absoluteString)\u{0}\(title)" }

    public init(title: String, url: URL) {
        self.title = title
        self.url = url
    }
}

public extension CalendarEvent {
    var connectURL: URL? {
        CalendarLink.web(meetingUrl) ?? CalendarLink.web(joinUrl?.absoluteString)
    }

    var calendarPage: URL? {
        CalendarLink.web(eventUrl)
    }

    var files: [CalendarFile] {
        (attachments ?? []).compactMap { attachment in
            guard let url = CalendarLink.web(attachment.url) else { return nil }
            let trimmed = attachment.title.trimmingCharacters(in: .whitespacesAndNewlines)
            return CalendarFile(title: trimmed.isEmpty ? CalendarLink.text(url) : attachment.title, url: url)
        }
    }

    var guests: [CalendarGuest] {
        if let attendees {
            return attendees
        }
        return people.map {
            CalendarGuest(name: $0, email: nil, response: nil, organizer: false, optional: false, me: false)
        }
    }

    var guestTotal: Int {
        attendeeCounts?.total ?? guests.count
    }

    var guestSummary: String {
        guard let counts = attendeeCounts else { return "" }
        let parts: [(Int, String)] = [
            (counts.accepted, "accepted"),
            (counts.maybe, "maybe"),
            (counts.declined, "declined"),
            (counts.notAnswered, "not answered"),
        ]
        return parts.compactMap { count, label in
            count > 0 ? "\(count) \(label)" : nil
        }.joined(separator: ", ")
    }
}

public extension CalendarGuest {
    var label: String {
        calendarPersonLabel(name: name, email: email)
    }

    /// The address under the name, when the name does not already say it.
    var detail: String? {
        calendarPersonDetail(name: name, email: email)
    }
}

public extension CalendarPerson {
    var label: String {
        calendarPersonLabel(name: name, email: email)
    }

    var detail: String? {
        calendarPersonDetail(name: name, email: email)
    }
}

private func calendarPersonDetail(name: String?, email: String?) -> String? {
    guard let shownName = trimmedNonEmpty(name), let address = trimmedNonEmpty(email),
          shownName.caseInsensitiveCompare(address) != .orderedSame else { return nil }
    return address
}

private func trimmedNonEmpty(_ value: String?) -> String? {
    guard let trimmed = value?.trimmingCharacters(in: .whitespacesAndNewlines), !trimmed.isEmpty else {
        return nil
    }
    return trimmed
}

private func calendarPersonLabel(name: String?, email: String?) -> String {
    trimmedNonEmpty(name) ?? trimmedNonEmpty(email) ?? "Unknown guest"
}
