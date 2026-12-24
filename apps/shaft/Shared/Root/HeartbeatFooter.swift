import SHAFTKit
import SwiftUI

struct HeartbeatFooter: View {
    var sidebarVisible: Bool
    @Environment(InstancesStore.self) private var store
    @Environment(\.scenePhase) private var scenePhase
    @State private var id = UUID()

    private var polling: Bool { sidebarVisible && scenePhase == .active }

    var body: some View {
        let samples = Dictionary(store.heartbeats.map { ($0.name, $0) }, uniquingKeysWith: { first, _ in first })
        let rows = store.instances.compactMap { instance in
            samples[instance.name].map { (sample: $0, running: instance.state == "in a cycle") }
        }
        let maxRows = 5
        VStack(spacing: 0) {
            if !rows.isEmpty { Divider().overlay(Color.hairline) }       // the list scrolls behind
            if rows.count > maxRows {
                ScrollView { rowStack(rows) }
                    .frame(height: CGFloat(maxRows) * HeartbeatRow.height)
            } else {
                rowStack(rows)
            }
        }
        .background(Color.elevated)
        .onAppear { store.setHeartbeatSidebar(id, visible: polling) }
        .onChange(of: polling) { _, visible in store.setHeartbeatSidebar(id, visible: visible) }
        .onDisappear { store.setHeartbeatSidebar(id, visible: false) }
    }

    private func rowStack(_ rows: [(sample: InstanceHeartbeat, running: Bool)]) -> some View {
        VStack(spacing: 0) {
            ForEach(rows, id: \.sample.id) { row in
                HeartbeatRow(sample: row.sample, running: row.running)
            }
        }
        #if os(iOS)
        // As the list's cells and their selection fill: the ring in the rows' state column, the name in their name column.
        .padding(.horizontal, SidebarMetrics.listMargin + SidebarMetrics.fillInset)
        #else
        .padding(.horizontal, Design.Space.s12)
        #endif
    }
}

private struct HeartbeatRow: View {
    let sample: InstanceHeartbeat
    let running: Bool
    @State private var showing = false
    #if os(iOS)
    @Environment(\.horizontalSizeClass) private var widthClass
    #endif

    /// An iPad's sidebar is pointed at as well as touched, and in landscape every row of the footer is one thread less in
    /// sight (2026-12-15): 36 there, a phone's 44.
    @MainActor static var height: CGFloat {
        #if os(iOS)
        UIDevice.current.userInterfaceIdiom == .pad ? 36 : 44
        #else
        30
        #endif
    }

    /// Above the row, which sits at the foot of the window: the Mac names the row's edge, iOS the popover's.
    private static let detailEdge: Edge = {
        #if os(iOS)
        .bottom
        #else
        .top
        #endif
    }()

    var body: some View {
        TimelineView(.everyMinute) { clock in
            Button { showing.toggle() } label: {
                ViewThatFits(in: .horizontal) {
                    line(now: clock.date, showHistogram: true)
                    line(now: clock.date, showHistogram: false)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .frame(height: 30)
                #if os(iOS)
                .padding(.horizontal, SidebarMetrics.rowInsets.leading - SidebarMetrics.fillInset)
                #else
                .padding(.horizontal, Design.Space.s4)
                #endif
                .background(showing ? Color.rowSelected : Color.clear,
                            in: RoundedRectangle(cornerRadius: Design.Radius.pill))
                .frame(height: Self.height)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel(Text(verbatim: sample.accessibilityLabel(now: clock.date, running: running)))
        }
        .popover(isPresented: $showing, arrowEdge: Self.detailEdge) {
            #if os(iOS)
            if widthClass == .compact {
                ScrollView { HeartbeatDetail(sample: sample).padding(.top, Design.Space.s8) }
                    .presentationCompactAdaptation(.sheet)
                    .presentationDetents([.medium])
                    .presentationDragIndicator(.visible)
            } else {
                HeartbeatDetail(sample: sample).frame(width: 300)
            }
            #else
            HeartbeatDetail(sample: sample).frame(width: 300)
            #endif
        }
    }

    private func line(now: Date, showHistogram: Bool) -> some View {
        HStack(spacing: Design.Space.s4) {
            ring(now: now)
                #if os(iOS)
                .frame(width: SidebarMetrics.state)
                .padding(.trailing, SidebarMetrics.stateGap - Design.Space.s4)
                #endif
            Text(verbatim: sample.name)
                .font(Design.Text.table.weight(.semibold))
                .fixedSize(horizontal: showHistogram, vertical: false)
                .foregroundStyle(Color.textPrimary)
            Text(verbatim: sample.cadenceText)
                .foregroundStyle(Color.textSecondary)
                .fixedSize()
            Spacer(minLength: 0)
            if showHistogram {
                HeartbeatHistogram(hourly: sample.hourly)
                    .frame(minWidth: 34, idealWidth: 34, maxWidth: 64)
                    .frame(height: 16)
            }
            let day = sample.window(24)
            Text(verbatim: "↓ \(InstanceHeartbeat.tokenText(day?.inputTokens ?? 0))")
                .foregroundStyle(Color.textPrimary)
                .fixedSize()
            Text(verbatim: "↑ \(InstanceHeartbeat.tokenText(day?.outputTokens ?? 0))")
                .foregroundStyle(Color.textSecondary)
                .fixedSize()
        }
        .font(Design.Text.metadata)
        .lineLimit(1)
    }

    private func ring(now: Date) -> some View {
        ZStack {
            Circle().strokeBorder(Color.hairline, lineWidth: 2)
            Circle()
                .trim(from: 0, to: sample.ringFraction(now: now, running: running))
                .stroke(Color.brand, style: StrokeStyle(lineWidth: 2, lineCap: .round))
                .rotationEffect(.degrees(-90))
                .padding(1)
            if running { Circle().fill(Color.brand).frame(width: Design.Space.s4, height: Design.Space.s4) }
        }
        .frame(width: Design.Space.s16, height: Design.Space.s16)
        .accessibilityHidden(true)
    }
}

private struct HeartbeatHistogram: View {
    let hourly: [InstanceHeartbeat.Hour]

    var body: some View {
        let peak = Double(max(hourly.map(\.inputTokens).max() ?? 0, 1))
        Canvas { context, size in
            let pitch = size.width / 24
            let first = 24 - min(24, hourly.count)
            for index in 0..<24 {
                let input = index < first ? 0 : hourly[hourly.count - 24 + index].inputTokens
                let height = max(1.5, size.height * Double(input) / peak)
                let bar = CGRect(x: pitch * Double(index), y: size.height - height,
                                 width: pitch * 0.72, height: height)
                context.fill(Path(bar), with: .color(Color.brand.opacity(index == 23 ? 1 : 0.45)))
            }
        }
        .accessibilityHidden(true)
    }
}

private struct HeartbeatDetail: View {
    let sample: InstanceHeartbeat

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s12) {
            VStack(alignment: .leading, spacing: Design.Space.s4) {
                Text(verbatim: sample.name)
                    .font(Design.Text.table.weight(.semibold))
                    .foregroundStyle(Color.textPrimary)
                let line = sample.detailLine(now: .now)
                if !line.isEmpty { Text(verbatim: line).foregroundStyle(Color.textSecondary) }
            }
            VStack(alignment: .leading, spacing: Design.Space.s4) {
                HStack {
                    Text("Tokens read / h")
                    Spacer()
                    Text("peak \(UsageWords.tokens(sample.hourly.map(\.inputTokens).max() ?? 0))")
                }
                .foregroundStyle(Color.textTertiary)
                HeartbeatHistogram(hourly: sample.hourly).frame(height: 40)
                if sample.hourly.count == 24 {
                    HStack(spacing: 0) {
                        ForEach([0, 6, 12, 18], id: \.self) { index in
                            Text(verbatim: String(sample.hourly[index].hour.suffix(2)))
                                .frame(maxWidth: .infinity, alignment: .leading)
                        }
                    }
                    .foregroundStyle(Color.textTertiary)
                    .accessibilityHidden(true)
                }
            }
            Divider()
            Grid(horizontalSpacing: Design.Space.s12, verticalSpacing: Design.Space.s8) {
                GridRow {
                    Text("Window").gridColumnAlignment(.leading)
                    Text("Read").gridColumnAlignment(.trailing)
                    Text("Written").gridColumnAlignment(.trailing)
                }
                .foregroundStyle(Color.textTertiary)
                Divider()
                windowRow("1 h", hours: 1)
                windowRow("24 h", hours: 24)
                windowRow("7 days", hours: 168)
            }
            if let share = sample.window(24)?.cachedPercent {
                Text("Read includes cached tokens (\(share)% in 24 h).").foregroundStyle(Color.textSecondary)
            }
            if let line = sample.dailySourceLine {
                Text(verbatim: line).foregroundStyle(Color.textSecondary)
            }
            if let plan = sample.plan, !plan.windows.isEmpty {
                Divider()
                TimelineView(.everyMinute) { clock in
                    VStack(alignment: .leading, spacing: Design.Space.s8) {
                        Text("Plan · \(plan.provider)").foregroundStyle(Color.textTertiary)
                        ForEach(plan.windows.indices, id: \.self) { index in
                            planRow(plan.windows[index], now: clock.date)
                        }
                    }
                }
            }
        }
        .font(Design.Text.metadata)
        .uxScreen("heartbeat.detail")
        .padding(Design.Space.s16)
    }

    private func planRow(_ window: InstanceHeartbeat.PlanWindow, now: Date) -> some View {
        let expired = window.expired(now: now)
        let fraction = min(1, max(0, window.usedPercent / 100))
        let level = UsageLevel.of(percent: window.usedPercent, expired: expired)
        return VStack(alignment: .leading, spacing: Design.Space.s4) {
            HStack(alignment: .firstTextBaseline) {
                Text(verbatim: window.name.prefix(1).uppercased() + window.name.dropFirst())
                Spacer(minLength: Design.Space.s8)
                if expired {
                    Text("\(UsageDashboard.percent(window.usedPercent)) used at last report")
                        .foregroundStyle(Color.textSecondary)
                        .multilineTextAlignment(.trailing)
                } else {
                    Text("\(window.leftPercent)% left").foregroundStyle(Color.textPrimary)
                }
            }
            GeometryReader { geo in
                ZStack(alignment: .leading) {
                    Capsule().fill(Color.hairline)
                    Capsule().fill(UsageColors.level(level)).frame(width: geo.size.width * fraction)
                }
            }
            .frame(height: Design.Space.s4)
            .accessibilityHidden(true)
            if let reset = window.resetText(now: now) {
                Text(verbatim: reset).foregroundStyle(Color.textSecondary)
            }
        }
    }

    private func windowRow(_ title: LocalizedStringKey, hours: Int) -> some View {
        let window = sample.window(hours)
        return GridRow {
            Text(title).foregroundStyle(Color.textSecondary)
                .frame(maxWidth: .infinity, alignment: .leading)
            Text(verbatim: InstanceHeartbeat.tokenText(window?.inputTokens ?? 0))
                .foregroundStyle(Color.textPrimary)
                .frame(maxWidth: .infinity, alignment: .trailing)
            Text(verbatim: InstanceHeartbeat.tokenText(window?.outputTokens ?? 0))
                .foregroundStyle(Color.textSecondary)
                .frame(maxWidth: .infinity, alignment: .trailing)
        }
    }
}
