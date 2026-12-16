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

struct ContactPersonGroup: Identifiable {
    let person: String
    let contacts: [Contact]
    var id: String { person }

    static func grouping(_ contacts: [Contact]) -> [Self] {
        Dictionary(grouping: contacts, by: \.person)
            .map { Self(person: $0.key, contacts: $0.value) }
            .sorted { $0.person.localizedStandardCompare($1.person) == .orderedAscending }
    }
}

/// One instance-to-instance chat with its status, last message time and waiting count.
struct ContactRow: View {
    let contact: Contact
    var showsChevron = false

    var body: some View {
        HStack(alignment: .center, spacing: Design.Space.s12) {
            ContactAvatar(name: contact.name, state: contact.state)
            VStack(alignment: .leading, spacing: 2) {
                HStack(alignment: .firstTextBaseline, spacing: Design.Space.s8) {
                    Text(verbatim: contact.conversationTitle)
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
                Text(contact.statusLine)
                    .font(.subheadline)
                    .foregroundStyle(contact.statusTint)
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
    var displayInstance: String { instance.prefix(1).uppercased() + instance.dropFirst() }
    var conversationTitle: String { "\(displayInstance) ↔ \(name)" }

    /// The row status shows the topics of a connection, else where the pairing stands or why it ended.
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
