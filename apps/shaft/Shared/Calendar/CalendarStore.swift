import Foundation
import Observation
import SHAFTKit

@MainActor
@Observable
final class CalendarStore {
    private let client: APIClient
    let instance: String
    private(set) var listing: CalendarListing?
    private(set) var loadedWindow: AgendaWindow?
    private(set) var windowRead = ReadState()
    var actionMessage: String?
    var actionFix: GoogleFix?
    var notice: String?
    var working = false
    private(set) var requestedWindow: AgendaWindow?
    private var generation = 0

    init(client: APIClient, instance: String) {
        self.client = client
        self.instance = instance
    }

    func refresh(_ window: AgendaWindow) async {
        guard !Task.isCancelled else { return }
        if requestedWindow != window {
            requestedWindow = window
            listing = nil
            loadedWindow = nil
            windowRead.reset()
        }
        generation += 1
        let request = generation
        let query = [URLQueryItem(name: "from", value: window.from), URLQueryItem(name: "to", value: window.to)]
        await client.restoreCached("/app/v1/calendar/\(instance)", query: query, as: CalendarListing.self,
                                   if: { loadedWindow != window && generation == request }) { value, _ in
            listing = value
            loadedWindow = window
        }
        guard request == generation, !Task.isCancelled else { return }
        do {
            let answer = try await client.calendar(instance: instance, from: window.from, to: window.to)
            guard request == generation, !Task.isCancelled else { return }
            listing = answer
            loadedWindow = window
            windowRead.succeed()
        } catch {
            guard request == generation, !Task.isCancelled else { return }
            windowRead.fail(error)
        }
    }

    func refreshCurrent() async {
        if let requestedWindow { await refresh(requestedWindow) }
    }

    func thread(for event: CalendarEvent, prepare: Bool) async throws -> CalendarThreadResponse {
        let answer = try await client.calendarThread(instance: instance, account: event.account,
                                                     calendarID: event.calendarId, eventID: event.eventId, prepare: prepare)
        if let index = listing?.events.firstIndex(where: { $0.id == event.id }) {
            listing?.events[index].threadId = answer.threadId
        }
        return answer
    }

    @discardableResult
    func mute(_ event: CalendarEvent) async throws -> Bool {
        let answer = try await client.calendarMute(instance: instance, account: event.account,
                                                   calendarID: event.calendarId, eventID: event.eventId, muted: !event.muted)
        if let listing {
            for index in listing.events.indices {
                let candidate = listing.events[index]
                if candidate.recurring && candidate.account == event.account
                    && candidate.calendarId == event.calendarId && candidate.title == event.title {
                    self.listing?.events[index].muted = answer.muted
                }
            }
        }
        return answer.muted
    }

    func decide(_ proposal: CalendarProposal, _ decision: Approval.Decision) async throws -> Approval {
        let answer = try await client.approval(proposal.id, decision)
        listing?.proposals.removeAll { $0.id == proposal.id }
        return answer
    }
}

enum CalendarViewMode: String, CaseIterable, Identifiable {
    case agenda
    case week

    static let storageKey = "calendar.view"

    var id: String { rawValue }
    var title: String {
        switch self {
        case .agenda: "Agenda"
        case .week: "Week"
        }
    }

    static func resolve(stored: String, compactWidth: Bool) -> CalendarViewMode {
        CalendarViewMode(rawValue: stored) ?? (compactWidth ? .agenda : .week)
    }
}

/// Date-only Google values and query boundaries are Gregorian days in the agenda's local time zone.
enum CalendarDate {
    static var calendar: Calendar {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = .autoupdatingCurrent
        calendar.firstWeekday = Calendar.current.firstWeekday
        return calendar
    }

    private static var dayFormat: Date.ISO8601FormatStyle {
        Date.ISO8601FormatStyle(timeZone: calendar.timeZone).year().month().day().dateSeparator(.dash)
    }

    static func day(_ date: Date) -> String { dayFormat.format(date) }

    static func parse(_ text: String, allDay: Bool) -> Date? {
        allDay ? try? dayFormat.parse(text) : SHAFTJSON.parseStamp(text)
    }
}

struct AgendaWindow: Equatable {
    let start: Date
    let dayCount: Int

    init(start: Date, dayCount: Int = 14) {
        self.start = start
        self.dayCount = dayCount
    }

    static func agenda(from date: Date, calendar: Calendar = CalendarDate.calendar) -> AgendaWindow {
        AgendaWindow(start: calendar.startOfDay(for: date), dayCount: 14)
    }

    static func week(containing date: Date, calendar: Calendar = CalendarDate.calendar) -> AgendaWindow {
        let weekStart = CalendarWeekLayout.weekDays(containing: date, calendar: calendar).first
            ?? calendar.startOfDay(for: date)
        return AgendaWindow(start: weekStart, dayCount: 7)
    }

    var end: Date { CalendarDate.calendar.date(byAdding: .day, value: max(dayCount - 1, 0), to: start) ?? start }
    var from: String { CalendarDate.day(start) }
    var to: String { CalendarDate.day(end) }

    func days(in listing: CalendarListing) -> [AgendaDay] {
        let calendar = CalendarDate.calendar
        let items = listing.events.map(AgendaItem.event) + listing.proposals.map(AgendaItem.proposal)
        let dated = items.compactMap { item in item.startDate.map { ($0, item) } }
            .sorted { lhs, rhs in
                if lhs.1.allDay != rhs.1.allDay { return lhs.1.allDay }
                return lhs.0 < rhs.0
            }
        return (0..<dayCount).compactMap { offset in
            guard let day = calendar.date(byAdding: .day, value: offset, to: start) else { return nil }
            let items = dated.compactMap { begins, item -> AgendaItem? in
                if calendar.isDate(begins, inSameDayAs: day) { return item }
                if case .event(let event) = item, event.allDay, begins < day,
                   let ends = CalendarDate.parse(event.end, allDay: true), day < ends { return item }
                return nil
            }
            return items.isEmpty ? nil : AgendaDay(id: day, items: items)
        }
    }
}

struct AgendaDay: Identifiable {
    let id: Date
    let items: [AgendaItem]

    var label: String {
        let formatted = id.formatted(.dateTime.weekday(.wide).month(.abbreviated).day())
        if CalendarDate.calendar.isDateInToday(id) { return "Today · \(formatted)" }
        if CalendarDate.calendar.isDateInTomorrow(id) { return "Tomorrow · \(formatted)" }
        return formatted
    }
}

enum AgendaItem: Identifiable {
    case event(CalendarEvent)
    case proposal(CalendarProposal)

    enum ID: Hashable {
        case event(CalendarEvent.ID)
        case proposal(String)
    }

    var id: ID {
        switch self {
        case .event(let event): .event(event.id)
        case .proposal(let proposal): .proposal(proposal.id)
        }
    }

    private var dates: (start: String, end: String, allDay: Bool) {
        switch self {
        case .event(let event): (event.start, event.end, event.allDay)
        case .proposal(let proposal): (proposal.start, proposal.end, proposal.allDay)
        }
    }

    var allDay: Bool { dates.allDay }
    var startDate: Date? { CalendarDate.parse(dates.start, allDay: allDay) }

    var timeLabel: String {
        if allDay { return "All day" }
        guard let startDate, let end = CalendarDate.parse(dates.end, allDay: false) else {
            return "\(dates.start) – \(dates.end)"
        }
        let sameDay = CalendarDate.calendar.isDate(startDate, inSameDayAs: end)
        let start = startDate.formatted(date: .omitted, time: .shortened)
        let finish = end.formatted(date: sameDay ? .omitted : .abbreviated, time: .shortened)
        return "\(start) – \(finish)"
    }

    /// The day too, for a card shown away from its day: "Monday, Dec 28 · 10:00 – 10:30". An all-day event names its
    /// last day, not the day after it that Google ends it on.
    var dayAndTimeLabel: String {
        guard let startDate else { return timeLabel }
        let day = Date.FormatStyle.dateTime.weekday(.wide).month(.abbreviated).day()
        let first = startDate.formatted(day)
        guard allDay else { return "\(first) · \(timeLabel)" }
        if let end = CalendarDate.parse(dates.end, allDay: true),
           let last = CalendarDate.calendar.date(byAdding: .day, value: -1, to: end), last > startDate {
            return "\(first) – \(last.formatted(day)) · \(timeLabel)"
        }
        return "\(first) · \(timeLabel)"
    }
}

enum CalendarActionError: LocalizedError {
    case joinLink
    case recording(String)

    var errorDescription: String? {
        switch self {
        case .joinLink: "Could not open the meeting link."
        case .recording(let message): message
        }
    }
}
