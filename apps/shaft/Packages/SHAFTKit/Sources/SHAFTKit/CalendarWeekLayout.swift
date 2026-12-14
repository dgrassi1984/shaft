import Foundation

public enum CalendarWeekEntry: Identifiable, Sendable {
    case event(CalendarEvent)
    case proposal(CalendarProposal)

    public enum ID: Hashable, Sendable {
        case event(CalendarEvent.ID)
        case proposal(String)
    }

    public var id: ID {
        switch self {
        case .event(let event): .event(event.id)
        case .proposal(let proposal): .proposal(proposal.id)
        }
    }

    public var allDay: Bool {
        switch self {
        case .event(let event): event.allDay
        case .proposal(let proposal): proposal.allDay
        }
    }

    public var start: String {
        switch self {
        case .event(let event): event.start
        case .proposal(let proposal): proposal.start
        }
    }

    public var end: String {
        switch self {
        case .event(let event): event.end
        case .proposal(let proposal): proposal.end
        }
    }

    public var title: String {
        switch self {
        case .event(let event): event.title
        case .proposal(let proposal): proposal.title
        }
    }
}

public struct CalendarWeekGrid: Sendable {
    public let days: [Date]
    public let allDay: [CalendarWeekLayout.PlacedAllDayItem<CalendarWeekEntry>]
    public let timedByDay: [[CalendarWeekLayout.PlacedTimedItem<CalendarWeekEntry>]]

    public var allDayRowCount: Int {
        allDay.map(\.row).max().map { $0 + 1 } ?? 0
    }
}

/// Pure, deterministic week-grid geometry and placement for calendar events and proposals.
public enum CalendarWeekLayout {
    public struct BlockFrame: Equatable, Sendable {
        public let y: Double
        public let height: Double

        public init(y: Double, height: Double) {
            self.y = y
            self.height = height
        }
    }

    public struct TimedSpan<Item: Sendable>: Sendable {
        public let item: Item
        public let startMinute: Double
        public let endMinute: Double

        public init(item: Item, startMinute: Double, endMinute: Double) {
            self.item = item
            self.startMinute = startMinute
            self.endMinute = endMinute
        }
    }

    public struct PlacedTimedItem<Item: Sendable>: Sendable {
        public let item: Item
        public let startMinute: Double
        public let endMinute: Double
        public let column: Int
        public let columnCount: Int

        public init(item: Item, startMinute: Double, endMinute: Double, column: Int, columnCount: Int) {
            self.item = item
            self.startMinute = startMinute
            self.endMinute = endMinute
            self.column = column
            self.columnCount = columnCount
        }
    }

    public struct AllDayInput<Item: Sendable>: Sendable {
        public let item: Item
        public let start: Date
        public let end: Date

        public init(item: Item, start: Date, end: Date) {
            self.item = item
            self.start = start
            self.end = end
        }
    }

    public struct PlacedAllDayItem<Item: Sendable>: Sendable {
        public let item: Item
        public let startColumn: Int
        public let span: Int
        public let row: Int
        public let startsBeforeWeek: Bool
        public let endsAfterWeek: Bool

        public init(item: Item, startColumn: Int, span: Int, row: Int,
                    startsBeforeWeek: Bool, endsAfterWeek: Bool) {
            self.item = item
            self.startColumn = startColumn
            self.span = span
            self.row = row
            self.startsBeforeWeek = startsBeforeWeek
            self.endsAfterWeek = endsAfterWeek
        }
    }

    /// Seven start-of-day dates for the week containing `date`, respecting `calendar.firstWeekday`.
    public static func weekDays(containing date: Date, calendar: Calendar) -> [Date] {
        let day = calendar.startOfDay(for: date)
        let weekday = calendar.component(.weekday, from: day)
        let offset = (weekday - calendar.firstWeekday + 7) % 7
        let start = calendar.date(byAdding: .day, value: -offset, to: day) ?? day
        return (0..<7).compactMap { calendar.date(byAdding: .day, value: $0, to: start) }
    }

    /// Vertical position (in points) for a minute-of-day in `0...1440`.
    public static func minuteToY(_ minute: Double, hourHeight: Double) -> Double {
        let clamped = min(max(minute, 0), 1440)
        return (clamped / 60.0) * hourHeight
    }

    /// Vertical frame (y and height) for a timed block, clamped within the 24-hour day.
    public static func blockFrame(startMinute: Double, endMinute: Double,
                                  hourHeight: Double, minimumHeight: Double = 20) -> BlockFrame {
        let totalHeight = 24.0 * hourHeight
        let startY = minuteToY(startMinute, hourHeight: hourHeight)
        let endY = minuteToY(max(endMinute, startMinute), hourHeight: hourHeight)
        let height = min(max(endY - startY, minimumHeight), totalHeight)
        let y = min(startY, max(0, totalHeight - height))
        return BlockFrame(y: y, height: height)
    }

    /// Clock-wall minute of day (`0..<1440`) for a date in `calendar`.
    public static func minuteOfDay(for date: Date, calendar: Calendar) -> Double {
        let parts = calendar.dateComponents([.hour, .minute, .second], from: date)
        return Double(parts.hour ?? 0) * 60.0 + Double(parts.minute ?? 0) + Double(parts.second ?? 0) / 60.0
    }

    /// Hour to scroll to initially: near `now` on today's week, otherwise 8:00.
    public static func initialScrollHour(days: [Date], now: Date, calendar: Calendar) -> Int {
        if days.contains(where: { calendar.isDate($0, inSameDayAs: now) }) {
            return max(0, calendar.component(.hour, from: now) - 1)
        }
        return 8
    }

    /// Greedy overlap column assignment per connected cluster of overlapping spans.
    /// Back-to-back spans (`a.endMinute == b.startMinute`) do not overlap.
    public static func assignOverlapColumns<Item: Sendable>(
        _ spans: [TimedSpan<Item>]
    ) -> [PlacedTimedItem<Item>] {
        guard !spans.isEmpty else { return [] }

        let indexed = spans.enumerated().map { index, span in
            let effectiveEnd = span.endMinute > span.startMinute ? span.endMinute : span.startMinute + 1
            return (index: index, span: span, effectiveEnd: effectiveEnd)
        }.sorted { lhs, rhs in
            if lhs.span.startMinute != rhs.span.startMinute {
                return lhs.span.startMinute < rhs.span.startMinute
            }
            if lhs.effectiveEnd != rhs.effectiveEnd {
                return lhs.effectiveEnd > rhs.effectiveEnd
            }
            return lhs.index < rhs.index
        }

        var placed: [PlacedTimedItem<Item>] = []
        placed.reserveCapacity(indexed.count)

        var cluster: [(span: TimedSpan<Item>, effectiveEnd: Double)] = []
        var clusterMaxEnd = -Double.infinity

        func flushCluster() {
            guard !cluster.isEmpty else { return }
            var columnEnds: [Double] = []
            var assigned: [(TimedSpan<Item>, Int)] = []
            assigned.reserveCapacity(cluster.count)

            for entry in cluster {
                if let col = columnEnds.firstIndex(where: { $0 <= entry.span.startMinute }) {
                    columnEnds[col] = entry.effectiveEnd
                    assigned.append((entry.span, col))
                } else {
                    let col = columnEnds.count
                    columnEnds.append(entry.effectiveEnd)
                    assigned.append((entry.span, col))
                }
            }

            let count = columnEnds.count
            for (span, col) in assigned {
                placed.append(PlacedTimedItem(
                    item: span.item,
                    startMinute: span.startMinute,
                    endMinute: span.endMinute,
                    column: col,
                    columnCount: count
                ))
            }
            cluster.removeAll(keepingCapacity: true)
        }

        for entry in indexed {
            if !cluster.isEmpty && entry.span.startMinute >= clusterMaxEnd {
                flushCluster()
                clusterMaxEnd = -Double.infinity
            }
            cluster.append((entry.span, entry.effectiveEnd))
            clusterMaxEnd = max(clusterMaxEnd, entry.effectiveEnd)
        }
        flushCluster()

        return placed
    }

    /// Clips all-day `[start, end)` civil-day spans to `days` and packs them into non-overlapping rows.
    public static func layoutAllDay<Item: Sendable>(
        _ items: [AllDayInput<Item>],
        days: [Date],
        calendar: Calendar
    ) -> [PlacedAllDayItem<Item>] {
        guard !days.isEmpty, !items.isEmpty else { return [] }
        let dayStarts = days.map { calendar.startOfDay(for: $0) }
        let weekStart = dayStarts[0]
        let afterWeekEnd = calendar.date(byAdding: .day, value: 1, to: dayStarts[dayStarts.count - 1])
            ?? dayStarts[dayStarts.count - 1]

        var clipped: [(index: Int, item: Item, startColumn: Int, span: Int, startsBeforeWeek: Bool, endsAfterWeek: Bool)] = []
        clipped.reserveCapacity(items.count)

        for (index, input) in items.enumerated() {
            let startDay = calendar.startOfDay(for: input.start)
            let rawEndDay = calendar.startOfDay(for: input.end)
            let endDay = rawEndDay > startDay
                ? rawEndDay
                : (calendar.date(byAdding: .day, value: 1, to: startDay) ?? startDay)

            var firstCol: Int?
            var lastCol: Int?
            for (col, day) in dayStarts.enumerated() where startDay <= day && day < endDay {
                if firstCol == nil { firstCol = col }
                lastCol = col
            }
            guard let startColumn = firstCol, let endColumn = lastCol else { continue }
            clipped.append((
                index: index,
                item: input.item,
                startColumn: startColumn,
                span: endColumn - startColumn + 1,
                startsBeforeWeek: startDay < weekStart,
                endsAfterWeek: endDay > afterWeekEnd
            ))
        }

        clipped.sort { lhs, rhs in
            if lhs.startColumn != rhs.startColumn { return lhs.startColumn < rhs.startColumn }
            if lhs.span != rhs.span { return lhs.span > rhs.span }
            return lhs.index < rhs.index
        }

        var rowEndColumns: [Int] = []
        var placed: [PlacedAllDayItem<Item>] = []
        placed.reserveCapacity(clipped.count)

        for item in clipped {
            let endCol = item.startColumn + item.span
            let row: Int
            if let existing = rowEndColumns.firstIndex(where: { $0 <= item.startColumn }) {
                rowEndColumns[existing] = endCol
                row = existing
            } else {
                row = rowEndColumns.count
                rowEndColumns.append(endCol)
            }
            placed.append(PlacedAllDayItem(
                item: item.item,
                startColumn: item.startColumn,
                span: item.span,
                row: row,
                startsBeforeWeek: item.startsBeforeWeek,
                endsAfterWeek: item.endsAfterWeek
            ))
        }

        return placed
    }

    /// Parses either a civil `YYYY-MM-DD` date in `timeZone` (for all-day items) or an RFC 3339 timestamp.
    public static func parseDate(_ text: String, allDay: Bool, timeZone: TimeZone) -> Date? {
        if allDay {
            let style = Date.ISO8601FormatStyle(timeZone: timeZone).year().month().day().dateSeparator(.dash)
            return try? style.parse(text)
        }
        return SHAFTJSON.parseStamp(text)
    }

    /// Builds the full all-day and per-day timed week grid from a `CalendarListing`.
    public static func build(listing: CalendarListing, days: [Date], calendar: Calendar) -> CalendarWeekGrid {
        let entries = listing.events.map(CalendarWeekEntry.event) + listing.proposals.map(CalendarWeekEntry.proposal)
        var allDayInputs: [AllDayInput<CalendarWeekEntry>] = []
        var timedEntries: [(entry: CalendarWeekEntry, start: Date, end: Date)] = []

        for entry in entries {
            guard let start = parseDate(entry.start, allDay: entry.allDay, timeZone: calendar.timeZone),
                  let end = parseDate(entry.end, allDay: entry.allDay, timeZone: calendar.timeZone) else {
                continue
            }
            if entry.allDay {
                allDayInputs.append(AllDayInput(item: entry, start: start, end: end))
            } else {
                timedEntries.append((entry, start, end))
            }
        }

        let placedAllDay = layoutAllDay(allDayInputs, days: days, calendar: calendar)
        let timedByDay: [[PlacedTimedItem<CalendarWeekEntry>]] = days.map { day in
            let dayStart = calendar.startOfDay(for: day)
            let nextDayStart = calendar.date(byAdding: .day, value: 1, to: dayStart) ?? dayStart
            var spans: [TimedSpan<CalendarWeekEntry>] = []

            for timed in timedEntries {
                if timed.end <= timed.start {
                    guard timed.start >= dayStart && timed.start < nextDayStart else { continue }
                    let minute = minuteOfDay(for: timed.start, calendar: calendar)
                    spans.append(TimedSpan(item: timed.entry, startMinute: minute, endMinute: minute))
                } else {
                    guard timed.start < nextDayStart && timed.end > dayStart else { continue }
                    let startMinute = timed.start <= dayStart ? 0.0 : minuteOfDay(for: timed.start, calendar: calendar)
                    var endMinute = timed.end >= nextDayStart ? 1440.0 : minuteOfDay(for: timed.end, calendar: calendar)
                    if endMinute < startMinute {
                        endMinute = min(1440.0, startMinute + timed.end.timeIntervalSince(timed.start) / 60.0)
                    }
                    spans.append(TimedSpan(item: timed.entry, startMinute: startMinute, endMinute: endMinute))
                }
            }

            return assignOverlapColumns(spans)
        }

        return CalendarWeekGrid(days: days, allDay: placedAllDay, timedByDay: timedByDay)
    }
}

extension CalendarWeekLayout.TimedSpan: Equatable where Item: Equatable {}
extension CalendarWeekLayout.PlacedTimedItem: Equatable where Item: Equatable {}
extension CalendarWeekLayout.AllDayInput: Equatable where Item: Equatable {}
extension CalendarWeekLayout.PlacedAllDayItem: Equatable where Item: Equatable {}
