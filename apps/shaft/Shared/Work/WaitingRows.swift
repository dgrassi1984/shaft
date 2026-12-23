import SHAFTKit
import SwiftUI

/// Labels and copy shared by waiting rows and the bulk ignore dialog.
enum WaitingLabels {
    static let gmailDraftsURL = URL(string: "https://mail.google.com/mail/#drafts")!

    /// Bulk Ignore confirmation title: 0 days means every open question.
    static func ignoreTitle(_ days: Int) -> String {
        switch days {
        case 0: String(localized: "Ignore all questions?")
        case 1: String(localized: "Ignore questions older than a day?")
        case 7: String(localized: "Ignore questions older than a week?")
        default: String(localized: "Ignore questions older than \(days) days?")
        }
    }

    static func ignoreActionTitle(_ item: WaitingItem) -> String {
        item.knownKind == .meeting ? String(localized: "Leave Unnamed") : String(localized: "Ignore")
    }

    static func primaryActionTitle(_ item: WaitingItem) -> String {
        switch item.knownKind {
        case .approval: String(localized: "Review…")
        case .question: String(localized: "Answer in Chat")
        case .ask: String(localized: "Open Chat")
        case .draft: String(localized: "Open in Gmail")
        case .reminder: String(localized: "Open Reminder")
        case .contact: String(localized: "Open Contacts")
        case .meeting: (item.voices ?? 0) > 0 ? String(localized: "Name Voices") : String(localized: "File Meeting")
        case nil: String(localized: "Open")
        }
    }

    static func primaryActionSymbol(_ item: WaitingItem) -> String {
        switch item.knownKind {
        case .approval: "checkmark.seal"
        case .question: "questionmark.bubble"
        case .ask: "bubble.left"
        case .draft: "envelope"
        case .reminder: "bell.badge"
        case .contact: "person.2"
        case .meeting: (item.voices ?? 0) > 0 ? "person.crop.circle.badge.questionmark" : "tray.and.arrow.down"
        case nil: "arrow.up.right"
        }
    }

    /// One-line subtitle for a waiting item in the Work list.
    static func subtitle(_ item: WaitingItem, work: WorkEntry?, showInstance: Bool) -> String {
        var parts: [String] = []
        if showInstance, let instance = item.instance, !instance.isEmpty {
            parts.append(instance)
        }
        if let group = work?.row.group { parts.append(group.name) }
        if let detail = item.detail, !detail.isEmpty { parts.append(detail) }
        return parts.joined(separator: " · ")
    }

    /// Compact time text on the trailing edge of a waiting row.
    static func stamp(_ item: WaitingItem, work: WorkEntry?, now: Date = Date()) -> String? {
        if item.knownKind == .approval, let until = item.until {
            return String(localized: "expires \(SidebarStamp.text(until, now: now))")
        }
        if let at = item.at ?? work?.row.at {
            return SidebarStamp.text(at, now: now)
        }
        return nil
    }
}

/// Actions wired to a waiting row, kept in one struct so `WaitingItemRow` stays reusable across list and detail views.
struct WaitingRowActions {
    var openWork: (() -> Void)?
    var openDestination: (() -> Void)?
    var review: (() -> Void)?
    var complete: (() -> Void)?
    var ignore: (() -> Void)?
}

/// One row in the "Waiting for you" section. Uses the work's title when linked, keeps the blue dot when changed,
/// and preserves the actions for reviewing, answering, completing and ignoring.
struct WaitingItemRow: View {
    let item: WaitingItem
    let work: WorkEntry?
    let showInstance: Bool
    let selected: Bool
    let actions: WaitingRowActions

    @ScaledMetric(relativeTo: .body) private var iconWidth = Design.Space.s24
    #if os(macOS)
    @State private var hovering = false
    #endif

    private var title: String {
        if let work, !work.row.title.isEmpty { return work.row.title }
        return item.displayTitle
    }

    private var subtitle: String {
        WaitingLabels.subtitle(item, work: work, showInstance: showInstance)
    }

    private var stamp: String? {
        WaitingLabels.stamp(item, work: work)
    }

    private var changed: Bool { work?.row.changed == true }

    private var primaryTap: (() -> Void)? {
        actions.openWork ?? actions.openDestination
    }

    private var accessibilityText: String {
        var parts = [item.kind, title]
        if item.title != title { parts.append(item.title) }
        if !subtitle.isEmpty { parts.append(subtitle) }
        if let stamp { parts.append(stamp) }
        if changed { parts.append(String(localized: "changed since you last looked")) }
        return parts.joined(separator: ", ")
    }

    var body: some View {
        HStack(alignment: .center, spacing: Design.Space.s4) {
            Button { primaryTap?() } label: {
                HStack(alignment: .firstTextBaseline, spacing: Design.Space.s8) {
                    Image(systemName: WaitingLabels.primaryActionSymbol(item))
                        .foregroundStyle(Color.warning)
                        .frame(width: iconWidth)
                        .accessibilityHidden(true)
                    VStack(alignment: .leading, spacing: 2) {
                        Text(verbatim: title)
                            .font(.subheadline.weight(.semibold))
                            .foregroundStyle(Color.textPrimary)
                            .lineLimit(1)
                        if item.title != title {
                            Text(verbatim: item.title)
                                .font(.footnote)
                                .foregroundStyle(Color.textPrimary)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        if !subtitle.isEmpty {
                            Text(verbatim: subtitle)
                                .font(.footnote)
                                .foregroundStyle(Color.textSecondary)
                                .lineLimit(2)
                        }
                    }
                    Spacer(minLength: Design.Space.s8)
                    HStack(spacing: 6) {
                        if let stamp {
                            Text(stamp)
                                .font(Design.Text.metadata)
                                .foregroundStyle(Color.textSecondary)
                                .fixedSize()
                        }
                        if changed {
                            Circle()
                                .fill(Color.brand)
                                .frame(width: 7, height: 7)
                                .accessibilityHidden(true)
                        }
                    }
                }
                .padding(.vertical, Design.Space.s8)
                .padding(.leading, Design.Space.s8)
                .padding(.trailing, hasTrailingControl ? Design.Space.s4 : Design.Space.s8)
                .frame(maxWidth: .infinity, alignment: .leading)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .disabled(primaryTap == nil)
            .accessibilityElement(children: .ignore)
            .accessibilityLabel(accessibilityText)
            .accessibilityHint(actions.openWork != nil ? "Shows work details" : "Opens it")
            .accessibilityAddTraits(selected ? .isSelected : [])

            if hasTrailingControl {
                trailingControl
                    .padding(.trailing, Design.Space.s4)
            }
        }
        .background(
            RoundedRectangle(cornerRadius: Design.Radius.card, style: .continuous)
                .fill(selected ? Color.rowSelected : Color.clear)
        )
        #if os(macOS)
        .onHover { hovering = $0 }
        #endif
        .contextMenu {
            if let openWork = actions.openWork {
                Button("Show Details", systemImage: "doc.text.magnifyingglass", action: openWork)
            }
            if let openDestination = actions.openDestination {
                Button(WaitingLabels.primaryActionTitle(item),
                       systemImage: WaitingLabels.primaryActionSymbol(item),
                       action: openDestination)
            }
            if let complete = actions.complete {
                Button("Complete", systemImage: "checkmark.circle", action: complete)
            }
            if let ignore = actions.ignore {
                Button(WaitingLabels.ignoreActionTitle(item), systemImage: "xmark.circle", role: .destructive, action: ignore)
            }
        }
        .accessibilityActions {
            if let openDestination = actions.openDestination {
                Button(WaitingLabels.primaryActionTitle(item), action: openDestination)
            }
            if let complete = actions.complete {
                Button("Complete", action: complete)
            }
            if let ignore = actions.ignore {
                Button(WaitingLabels.ignoreActionTitle(item), action: ignore)
            }
        }
    }

    private var hasTrailingControl: Bool {
        #if os(macOS)
        actions.complete != nil || actions.review != nil || actions.ignore != nil
        #else
        actions.complete != nil || actions.review != nil
        #endif
    }

    @ViewBuilder
    private var trailingControl: some View {
        if let complete = actions.complete {
            Button(action: complete) {
                Image(systemName: "circle")
                    .font(.subheadline)
                    .foregroundStyle(Color.brand)
                    .frame(width: 28, height: 28)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel("Complete \(title)")
            .help("Mark reminder complete")
        } else if let review = actions.review {
            Button("Review…", action: review)
                .buttonStyle(.bordered)
                .controlSize(.small)
        }
        #if os(macOS)
        if actions.complete == nil, actions.review == nil, let ignore = actions.ignore {
            Button(action: ignore) {
                Image(systemName: "xmark")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(Color.textSecondary)
                    .frame(width: 28, height: 28)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .opacity(hovering ? 1 : 0)
            .allowsHitTesting(hovering)
            .accessibilityHidden(!hovering)
            .accessibilityLabel("\(WaitingLabels.ignoreActionTitle(item)) \(title)")
            .help(item.knownKind == .meeting ? WaitingLabels.ignoreActionTitle(item) :
                  (item.knownKind == .question ? "Ignore this question: it leaves this list and its chat" : "Ignore this item"))
        }
        #endif
    }
}
