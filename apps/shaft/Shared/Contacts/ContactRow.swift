import SHAFTKit
import SwiftUI

/// A contact's initials in a round chip: the same on the Contacts list, in Settings and at the top of its details.
struct ContactAvatar: View {
    let name: String
    var state: ContactState = .active
    var size: CGFloat = 36

    private var initials: String {
        let words = name.split(whereSeparator: { $0.isWhitespace || $0 == "-" }).prefix(2)
        let letters = words.compactMap(\.first).map { String($0).uppercased() }.joined()
        return letters.isEmpty ? "?" : letters
    }

    private var live: Bool { state == .active || state.isPairing }

    var body: some View {
        Text(verbatim: initials)
            .font(.system(size: size * 0.38, weight: .semibold, design: .rounded))
            .foregroundStyle(live ? Color.brand : Color.textSecondary)
            .frame(width: size, height: size)
            .background(Circle().fill(live ? Color.brand.opacity(0.16) : Color.hairline))
            .accessibilityHidden(true)
    }
}

/// One contact in a list: initials, the name and, on a second line, the instance and what is going on, with the
/// last message's time and the count of messages waiting for the operator on the right.
struct ContactRow: View {
    let contact: Contact
    var showsChevron = false

    var body: some View {
        HStack(alignment: .center, spacing: Design.Space.s12) {
            ContactAvatar(name: contact.name, state: contact.state)
            VStack(alignment: .leading, spacing: 2) {
                HStack(alignment: .firstTextBaseline, spacing: Design.Space.s8) {
                    Text(verbatim: contact.name)
                        .font(.body.weight(.semibold))
                        .foregroundStyle(contact.state == .ended ? Color.textSecondary : Color.textPrimary)
                        .lineLimit(1)
                    if contact.topics.contains(where: \.hasChangedDocuments) { ContactDocumentChangedMark() }
                    Spacer(minLength: Design.Space.s8)
                    if let at = contact.lastAt {
                        Text(verbatim: ContactRow.time(at))
                            .font(.caption.monospacedDigit())
                            .foregroundStyle(Color.textSecondary)
                    }
                }
                HStack(alignment: .firstTextBaseline, spacing: Design.Space.s4) {
                    Text(verbatim: contact.instance)
                    Text(verbatim: "·").accessibilityHidden(true)
                    Text(contact.statusLine)
                        .foregroundStyle(contact.statusTint)
                        .lineLimit(1)
                }
                .font(.subheadline)
                .foregroundStyle(Color.textSecondary)
                .lineLimit(1)
            }
            if let waiting = contact.waiting, waiting > 0 {
                Text("\(waiting)")
                    .font(.caption.weight(.semibold).monospacedDigit())
                    .foregroundStyle(Color.onAccent)
                    .padding(.horizontal, 7).padding(.vertical, 2)
                    .background(Capsule().fill(Color.danger))
                    .accessibilityLabel("\(waiting) waiting")
            }
            if showsChevron {
                Image(systemName: "chevron.right")
                    .font(.footnote.weight(.semibold))
                    .foregroundStyle(Color.textTertiary)
                    .accessibilityHidden(true)
            }
        }
        .contentShape(Rectangle())
        .accessibilityElement(children: .combine)
    }

    /// Today's time, else the day: the same as a meeting's row.
    static func time(_ date: Date) -> String {
        Calendar.current.isDateInToday(date)
            ? date.formatted(date: .omitted, time: .shortened)
            : date.formatted(.dateTime.day().month(.abbreviated))
    }
}

extension Contact {
    /// What the row says after the instance: the topics of a connection, else where the pairing stands or why it ended.
    var statusLine: LocalizedStringKey {
        switch state {
        case .active:
            let names = topics.filter(\.on).map(\.name)
            return names.isEmpty ? "No topics on" : "\(names.joined(separator: ", "))"
        case .blocked: return "Blocked"
        case .invited: return "Invitation not used yet"
        case .joining: return "Waiting for a reply"
        case .compare: return "Compare the codes"
        case .waiting: return "Waiting for them to confirm"
        case .ended: return reason.shortLabel
        case .unknown: return "Unknown state"
        }
    }

    var statusTint: Color {
        switch state {
        case .compare: Color.warning
        case .blocked: Color.danger
        default: Color.textSecondary
        }
    }
}

extension Optional where Wrapped == ContactEndReason {
    var shortLabel: LocalizedStringKey {
        switch self {
        case .expired: "Invitation expired"
        case .used: "Invitation used by someone else"
        case .declined: "Declined"
        case .changed: "Codes did not match"
        case .restored: "Needs pairing again"
        case .removed: "Removed by them"
        case .lost: "Connection lost"
        case .unknown, nil: "Ended"
        }
    }
}
