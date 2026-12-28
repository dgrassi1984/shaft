import SHAFTKit
import SwiftUI

struct CalendarWeekView: View {
    let listing: CalendarListing
    let selectedDate: Date
    let actions: CalendarActions
    let read: ReadState
    let openAccess: () -> Void

    private static let hourHeight: CGFloat = 48
    private static let timeGutterWidth: CGFloat = 52
    private static let minDayColumnWidth: CGFloat = 68
    private static let allDayRowHeight: CGFloat = 24
    private static let minTimedBlockHeight: CGFloat = 20
    private static var timelineHeight: CGFloat { hourHeight * 24 }

    private var calendar: Calendar { CalendarDate.calendar }

    private var grid: CalendarWeekGrid {
        let days = CalendarWeekLayout.weekDays(containing: selectedDate, calendar: calendar)
        return CalendarWeekLayout.build(listing: listing, days: days, calendar: calendar)
    }

    var body: some View {
        let weekGrid = grid
        let hasRows = !weekGrid.allDay.isEmpty || weekGrid.timedByDay.contains { !$0.isEmpty }
        VStack(spacing: 0) {
            if !listing.problems.isEmpty {
                VStack(spacing: Design.Space.s8) {
                    ForEach(listing.problems, id: \.account) { problem in
                        CalendarProblemBanner(message: "\(problem.account) · \(problem.message)")
                    }
                }
                .padding(.horizontal, Design.Space.gutter)
                .padding(.top, Design.Space.s12)
            }
            if read.confirmed && listing.problems.isEmpty && listing.accounts == 0 {
                CalendarNoAccountView(openAccess: openAccess)
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                GeometryReader { geometry in
                    let availableForDays = max(0, geometry.size.width - Self.timeGutterWidth)
                    let dayCount = CGFloat(max(weekGrid.days.count, 1))
                    let dayWidth = max(availableForDays / dayCount, Self.minDayColumnWidth)
                    let gridWidth = dayWidth * dayCount
                    let totalWidth = Self.timeGutterWidth + gridWidth
                    let needsHorizontalScroll = gridWidth > availableForDays + 0.5

                    if needsHorizontalScroll {
                        ScrollViewReader { horizontalProxy in
                            ScrollView(.horizontal) {
                                weekContent(grid: weekGrid, totalWidth: totalWidth, dayWidth: dayWidth,
                                            height: geometry.size.height)
                            }
                            .onAppear { scrollToSelectedDay(horizontalProxy, days: weekGrid.days) }
                            .onChange(of: selectedDate) { scrollToSelectedDay(horizontalProxy, days: weekGrid.days) }
                        }
                    } else {
                        weekContent(grid: weekGrid, totalWidth: totalWidth, dayWidth: dayWidth,
                                    height: geometry.size.height)
                    }
                }
                .overlay(alignment: .top) {
                    if read.isPending(hasRows: hasRows) {
                        LoadPending("Loading calendar…")
                            .allowsHitTesting(false)
                    } else if read.isUpdating(hasRows: hasRows) {
                        LoadUpdating()
                            .padding(Design.Space.s8)
                            .background(Color.elevated, in: RoundedRectangle(cornerRadius: Design.Radius.card))
                            .allowsHitTesting(false)
                    }
                }
            }
        }
    }

    private func weekContent(grid: CalendarWeekGrid, totalWidth: CGFloat, dayWidth: CGFloat, height: CGFloat) -> some View {
        VStack(spacing: 0) {
            dayHeaders(days: grid.days, dayWidth: dayWidth)
            if !grid.allDay.isEmpty {
                Divider()
                allDayStrip(grid: grid, dayWidth: dayWidth)
            }
            Divider()
            timeline(grid: grid, dayWidth: dayWidth)
        }
        .frame(width: totalWidth, height: height, alignment: .top)
    }

    private func dayHeaders(days: [Date], dayWidth: CGFloat) -> some View {
        HStack(spacing: 0) {
            Color.clear.frame(width: Self.timeGutterWidth, height: 1)
            ForEach(Array(days.enumerated()), id: \.offset) { index, day in
                let isToday = calendar.isDateInToday(day)
                VStack(spacing: Design.Space.s4) {
                    Text(day.formatted(.dateTime.weekday(.abbreviated)))
                        .font(.caption.weight(.medium))
                        .foregroundStyle(isToday ? Color.brand : Color.textSecondary)
                    Text(day.formatted(.dateTime.day()))
                        .font(.subheadline.weight(isToday ? .semibold : .regular).monospacedDigit())
                        .foregroundStyle(isToday ? Color.onAccent : Color.textPrimary)
                        .frame(width: 28, height: 28)
                        .background {
                            if isToday {
                                Circle().fill(Color.brand)
                            }
                        }
                }
                .frame(width: dayWidth)
                .padding(.vertical, Design.Space.s8)
                .id(Self.dayAnchorID(index))
                .accessibilityElement(children: .combine)
                .accessibilityAddTraits(.isHeader)
            }
        }
        .background(Color.canvas)
    }

    private func allDayStrip(grid: CalendarWeekGrid, dayWidth: CGFloat) -> some View {
        let rows = grid.allDayRowCount
        let rowSpacing = Design.Space.s4
        let stripHeight = CGFloat(rows) * Self.allDayRowHeight
            + CGFloat(max(rows - 1, 0)) * rowSpacing
            + Design.Space.s8
        let gridWidth = dayWidth * CGFloat(grid.days.count)

        return HStack(alignment: .top, spacing: 0) {
            Text("All day")
                .font(.caption2)
                .foregroundStyle(Color.textSecondary)
                .padding(.trailing, Design.Space.s8)
                .frame(width: Self.timeGutterWidth, height: stripHeight, alignment: .trailing)
            ZStack(alignment: .topLeading) {
                HStack(spacing: 0) {
                    ForEach(0..<grid.days.count, id: \.self) { _ in
                        Rectangle()
                            .fill(Color.hairline)
                            .frame(width: 1, height: stripHeight)
                        Spacer(minLength: 0)
                    }
                }
                .allowsHitTesting(false)

                ForEach(grid.allDay, id: \.item.id) { placed in
                    let x = CGFloat(placed.startColumn) * dayWidth + 2
                    let width = max(CGFloat(placed.span) * dayWidth - 4, 12)
                    let y = Design.Space.s4 + CGFloat(placed.row) * (Self.allDayRowHeight + rowSpacing)
                    WeekAllDayBlock(placed: placed, actions: actions)
                        .frame(width: width, height: Self.allDayRowHeight)
                        .padding(.leading, x)
                        .padding(.top, y)
                }
            }
            .frame(width: gridWidth, height: stripHeight, alignment: .topLeading)
        }
        .background(Color.canvas)
    }

    private func timeline(grid: CalendarWeekGrid, dayWidth: CGFloat) -> some View {
        ScrollViewReader { proxy in
            ScrollView(.vertical) {
                TimelineView(.periodic(from: .now, by: 60)) { context in
                    HStack(alignment: .top, spacing: 0) {
                        timeGutter(referenceDay: grid.days.first ?? selectedDate)
                        HStack(spacing: 0) {
                            ForEach(Array(grid.days.enumerated()), id: \.offset) { dayIndex, day in
                                dayColumn(
                                    day: day,
                                    items: grid.timedByDay[dayIndex],
                                    dayWidth: dayWidth,
                                    now: context.date
                                )
                            }
                        }
                    }
                    .frame(height: Self.timelineHeight, alignment: .top)
                }
            }
            .onAppear { scrollToInitialHour(proxy, days: grid.days) }
            .onChange(of: grid.days) { scrollToInitialHour(proxy, days: grid.days) }
        }
    }

    private func timeGutter(referenceDay: Date) -> some View {
        VStack(spacing: 0) {
            ForEach(0..<24, id: \.self) { hour in
                ZStack(alignment: .topTrailing) {
                    Color.clear
                    if hour > 0 {
                        Text(hourLabel(hour, referenceDay: referenceDay))
                            .font(.caption2.monospacedDigit())
                            .foregroundStyle(Color.textSecondary)
                            .padding(.trailing, Design.Space.s8)
                            .offset(y: -7)
                    }
                }
                .frame(width: Self.timeGutterWidth, height: Self.hourHeight, alignment: .topTrailing)
                .id(Self.hourAnchorID(hour))
            }
        }
    }

    private func dayColumn(
        day: Date,
        items: [CalendarWeekLayout.PlacedTimedItem<CalendarWeekEntry>],
        dayWidth: CGFloat,
        now: Date
    ) -> some View {
        ZStack(alignment: .topLeading) {
            VStack(spacing: 0) {
                ForEach(0..<24, id: \.self) { _ in
                    VStack(spacing: 0) {
                        Rectangle().fill(Color.hairline).frame(height: 1)
                        Spacer(minLength: 0)
                    }
                    .frame(height: Self.hourHeight)
                }
            }
            .allowsHitTesting(false)

            Rectangle()
                .fill(Color.hairline)
                .frame(width: 1, height: Self.timelineHeight)
                .allowsHitTesting(false)

            ForEach(items, id: \.item.id) { placed in
                let frame = CalendarWeekLayout.blockFrame(
                    startMinute: placed.startMinute,
                    endMinute: placed.endMinute,
                    hourHeight: Double(Self.hourHeight),
                    minimumHeight: Double(Self.minTimedBlockHeight)
                )
                let colWidth = (dayWidth - 4) / CGFloat(max(placed.columnCount, 1))
                let x = 2 + CGFloat(placed.column) * colWidth
                let width = max(colWidth - 2, 8)

                WeekTimedBlock(entry: placed.item, height: CGFloat(frame.height), actions: actions)
                    .frame(width: width, height: CGFloat(frame.height))
                    .padding(.leading, x)
                    .padding(.top, CGFloat(frame.y))
            }

            if calendar.isDate(day, inSameDayAs: now) {
                let minute = CalendarWeekLayout.minuteOfDay(for: now, calendar: calendar)
                let y = CGFloat(CalendarWeekLayout.minuteToY(minute, hourHeight: Double(Self.hourHeight)))
                nowIndicator(width: dayWidth)
                    .padding(.top, max(0, y - 4))
                    .allowsHitTesting(false)
            }
        }
        .frame(width: dayWidth, height: Self.timelineHeight, alignment: .topLeading)
    }

    private func nowIndicator(width: CGFloat) -> some View {
        HStack(spacing: 0) {
            Circle()
                .fill(Color.danger)
                .frame(width: 8, height: 8)
            Rectangle()
                .fill(Color.danger)
                .frame(height: 1.5)
        }
        .frame(width: width, height: 8, alignment: .leading)
        .accessibilityHidden(true)
    }

    private func hourLabel(_ hour: Int, referenceDay: Date) -> String {
        guard let date = calendar.date(bySettingHour: hour, minute: 0, second: 0, of: referenceDay) else {
            return "\(hour):00"
        }
        return date.formatted(.dateTime.hour())
    }

    private func scrollToInitialHour(_ proxy: ScrollViewProxy, days: [Date]) {
        let hour = CalendarWeekLayout.initialScrollHour(days: days, now: .now, calendar: calendar)
        proxy.scrollTo(Self.hourAnchorID(hour), anchor: .top)
    }

    private func scrollToSelectedDay(_ proxy: ScrollViewProxy, days: [Date]) {
        guard let index = days.firstIndex(where: { calendar.isDate($0, inSameDayAs: selectedDate) }) else { return }
        proxy.scrollTo(Self.dayAnchorID(index), anchor: .center)
    }

    private static func hourAnchorID(_ hour: Int) -> String { "week-hour-\(hour)" }
    private static func dayAnchorID(_ index: Int) -> String { "week-day-\(index)" }
}

private struct WeekTimedBlock: View {
    let entry: CalendarWeekEntry
    let height: CGFloat
    let actions: CalendarActions
    @State private var showing = false

    var body: some View {
        Button {
            showing = true
        } label: {
            blockContent
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
                .contentShape(RoundedRectangle(cornerRadius: Design.Radius.pill))
        }
        .buttonStyle(.plain)
        .accessibilityLabel(accessibilityLabel)
        .contextMenu {
            switch entry {
            case .event(let event): actions.eventMenu(event)
            case .proposal(let proposal): actions.proposalMenu(proposal)
            }
        }
        .popover(isPresented: $showing) {
            WeekEntryPopover(entry: entry, actions: actions) { showing = false }
        }
    }

    @ViewBuilder
    private var blockContent: some View {
        let shape = RoundedRectangle(cornerRadius: Design.Radius.pill)
        switch entry {
        case .event(let event):
            let tint = actions.eventColor(event.color)
            let ended = CalendarDate.parse(event.end, allDay: event.allDay).map { $0 <= .now } ?? false
            HStack(alignment: .top, spacing: 0) {
                AccentBar(color: tint)
                VStack(alignment: .leading, spacing: 1) {
                    HStack(alignment: .top, spacing: 2) {
                        if event.recurring && event.muted {
                            Image(systemName: "bell.slash")
                                .font(.caption)
                                .foregroundStyle(Color.textSecondary)
                        }
                        Text(event.title)
                            .font(.caption.weight(.medium))
                            .foregroundStyle(ended ? Color.textSecondary : Color.textPrimary)
                            .lineLimit(height >= 44 ? 2 : 1)
                    }
                    if height >= 30 {
                        Text(AgendaItem.event(event).timeLabel)
                            .font(.caption2.monospacedDigit())
                            .foregroundStyle(Color.textSecondary)
                            .lineLimit(1)
                    }
                }
                .padding(.horizontal, Design.Space.s4)
                .padding(.vertical, 2)
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            }
            .background(tint.opacity(0.16), in: shape)
            .clipShape(shape)
            .overlay {
                shape.strokeBorder(tint.opacity(0.30), lineWidth: 0.5)
                    .allowsHitTesting(false)
            }
            .opacity(event.response == "declined" ? 0.6 : 1)

        case .proposal(let proposal):
            VStack(alignment: .leading, spacing: 1) {
                Text(proposal.title)
                    .font(.caption.weight(.medium))
                    .foregroundStyle(Color.textPrimary)
                    .lineLimit(height >= 44 ? 2 : 1)
                if height >= 30 {
                    Text(AgendaItem.proposal(proposal).timeLabel)
                        .font(.caption2.monospacedDigit())
                        .foregroundStyle(Color.textSecondary)
                        .lineLimit(1)
                }
            }
            .padding(.horizontal, Design.Space.s4)
            .padding(.vertical, 2)
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            .background(Color.elevated, in: shape)
            .clipShape(shape)
            .overlay {
                shape.strokeBorder(Color.textTertiary, style: StrokeStyle(lineWidth: 1, dash: [4, 4]))
                    .allowsHitTesting(false)
            }
        }
    }

    private var accessibilityLabel: String {
        switch entry {
        case .event(let event):
            let time = AgendaItem.event(event).timeLabel
            let status = event.response == "declined" ? ", declined" : ""
            let muted = event.recurring && event.muted ? ", series muted" : ""
            return "\(event.title), \(time)\(status)\(muted)"
        case .proposal(let proposal):
            return "\(proposal.headline), \(proposal.title), \(AgendaItem.proposal(proposal).timeLabel)"
        }
    }
}

private struct WeekAllDayBlock: View {
    let placed: CalendarWeekLayout.PlacedAllDayItem<CalendarWeekEntry>
    let actions: CalendarActions
    @State private var showing = false

    var body: some View {
        Button {
            showing = true
        } label: {
            blockContent
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .leading)
                .contentShape(RoundedRectangle(cornerRadius: Design.Radius.pill))
        }
        .buttonStyle(.plain)
        .accessibilityLabel(accessibilityLabel)
        .contextMenu {
            switch placed.item {
            case .event(let event): actions.eventMenu(event)
            case .proposal(let proposal): actions.proposalMenu(proposal)
            }
        }
        .popover(isPresented: $showing) {
            WeekEntryPopover(entry: placed.item, actions: actions) { showing = false }
        }
    }

    @ViewBuilder
    private var blockContent: some View {
        let shape = RoundedRectangle(cornerRadius: Design.Radius.pill)
        switch placed.item {
        case .event(let event):
            let tint = actions.eventColor(event.color)
            HStack(spacing: 0) {
                if !placed.startsBeforeWeek {
                    AccentBar(color: tint)
                }
                if event.recurring && event.muted {
                    Image(systemName: "bell.slash")
                        .font(.caption)
                        .foregroundStyle(Color.textSecondary)
                        .padding(.leading, Design.Space.s4)
                }
                Text(event.title)
                    .font(.caption.weight(.medium))
                    .foregroundStyle(Color.textPrimary)
                    .lineLimit(1)
                    .padding(.horizontal, Design.Space.s4)
                Spacer(minLength: 0)
            }
            .background(tint.opacity(0.18), in: shape)
            .clipShape(shape)
            .overlay {
                shape.strokeBorder(tint.opacity(0.30), lineWidth: 0.5)
                    .allowsHitTesting(false)
            }
            .opacity(event.response == "declined" ? 0.6 : 1)

        case .proposal(let proposal):
            HStack(spacing: 0) {
                Text(proposal.title)
                    .font(.caption.weight(.medium))
                    .foregroundStyle(Color.textPrimary)
                    .lineLimit(1)
                    .padding(.horizontal, Design.Space.s4)
                Spacer(minLength: 0)
            }
            .background(Color.elevated, in: shape)
            .clipShape(shape)
            .overlay {
                shape.strokeBorder(Color.textTertiary, style: StrokeStyle(lineWidth: 1, dash: [4, 4]))
                    .allowsHitTesting(false)
            }
        }
    }

    private var accessibilityLabel: String {
        switch placed.item {
        case .event(let event):
            let status = event.response == "declined" ? ", declined" : ""
            let muted = event.recurring && event.muted ? ", series muted" : ""
            return "\(event.title), All day\(status)\(muted)"
        case .proposal(let proposal):
            return "\(proposal.headline), \(proposal.title), All day"
        }
    }
}

struct WeekEntryPopover: View {
    let entry: CalendarWeekEntry
    let actions: CalendarActions
    let dismiss: () -> Void
    #if os(iOS)
    @Environment(\.horizontalSizeClass) private var horizontalSizeClass
    #endif

    private var uxName: UXWord {
        switch entry {
        case .event: "event"
        case .proposal: "calendar.proposal"
        }
    }

    var body: some View {
        sheet.uxScreen(uxName)
    }

    @ViewBuilder private var sheet: some View {
        #if os(iOS)
        if horizontalSizeClass == .compact {
            ScrollView { compact }
                .presentationCompactAdaptation(.sheet)
                .presentationDetents([.medium, .large])
                .presentationDragIndicator(.visible)
        } else {
            popover
        }
        #else
        popover
        #endif
    }

    #if os(iOS)
    @ViewBuilder private var compact: some View {
        switch entry {
        case .event(let event):
            CalendarEventCard(event: event, actions: actions, dismiss: dismiss)
                .padding(Design.Space.gutter)
        case .proposal(let proposal): content(proposal)
        }
    }
    #endif

    @ViewBuilder private var popover: some View {
        switch entry {
        case .event(let event): CalendarEventPopover(event: event, actions: actions, dismiss: dismiss)
        case .proposal(let proposal): content(proposal).frame(width: 300)
        }
    }

    private func content(_ proposal: CalendarProposal) -> some View {
        CalendarProposalContent(proposal: proposal, actions: actions, onTrigger: dismiss)
            .padding(Design.Space.s16)
    }
}
