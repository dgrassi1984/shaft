import SHAFTKit
import SwiftUI

/// An event in full: when, where to connect, what to do with it, who is invited, where and what about.
/// Everything the event says is written by whoever sent it: shown as plain text, and every link beside its real host.
struct CalendarEventCard: View {
    let event: CalendarEvent
    let actions: CalendarActions
    var dismiss: (() -> Void)?
    @State private var allGuests = false
    @State private var wholeDescription = false

    private static let guestsShown = 6
    private static let linesShown = 8

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s16) {
            header
            if let url = event.connectURL { connect(url) }
            actionButtons
            if place != nil || !event.otherRooms.isEmpty { location }
            if !event.guests.isEmpty || event.organizer != nil || event.attendeesHidden == true { people }
            if let description = event.description, !description.isEmpty { about(description) }
            if !event.files.isEmpty { attachments }
            if let page = event.calendarPage {
                Link(destination: page) { Label("Open in Google Calendar", systemImage: "arrow.up.right.square") }
                    .font(.callout)
            }
        }
        .foregroundStyle(Color.textPrimary)
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    // MARK: - When

    private var header: some View {
        HStack(alignment: .firstTextBaseline, spacing: Design.Space.s8) {
            Circle()
                .fill(actions.eventColor(event.color))
                .frame(width: 10, height: 10)
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: Design.Space.s4) {
                Text(verbatim: event.title)
                    .font(.title3.weight(.semibold))
                    .fixedSize(horizontal: false, vertical: true)
                    .textSelection(.enabled)
                    .accessibilityAddTraits(.isHeader)
                Text(verbatim: AgendaItem.event(event).dayAndTimeLabel)
                    .font(.callout.monospacedDigit())
                    .fixedSize(horizontal: false, vertical: true)
                Group {
                    Text(verbatim: event.calendar == event.account ? event.calendar : "\(event.calendar) · \(event.account)")
                        .lineLimit(1)
                        .truncationMode(.middle)
                    if event.recurring {
                        if event.muted {
                            Label("Repeats · Series muted", systemImage: "bell.slash")
                        } else {
                            Label("Repeats", systemImage: "repeat")
                        }
                    }
                }
                .font(.caption)
                .foregroundStyle(Color.textSecondary)
                if let answer = GuestAnswer(event.response) {
                    Label(answer.ofOperator, systemImage: answer.symbol)
                        .font(.caption.weight(.medium))
                        .foregroundStyle(answer.color)
                        .padding(.top, 2)
                }
            }
        }
    }

    // MARK: - Where to connect

    private func connect(_ url: URL) -> some View {
        VStack(alignment: .leading, spacing: Design.Space.s12) {
            HStack(alignment: .top, spacing: Design.Space.s8) {
                Image(systemName: "video")
                    .foregroundStyle(Color.textSecondary)
                    .accessibilityHidden(true)
                Link(destination: url) {
                    VStack(alignment: .leading, spacing: 0) {
                        // Never cut: a long host can begin like a known service and end elsewhere.
                        Text(verbatim: TextLinks.label(for: url))
                            .fontWeight(.medium)
                            .fixedSize(horizontal: false, vertical: true)
                        if let path = CalendarLink.path(url) {
                            Text(verbatim: path)
                                .font(.caption)
                                .foregroundStyle(Color.textSecondary)
                                .lineLimit(1)
                                .truncationMode(.middle)
                        }
                    }
                    .multilineTextAlignment(.leading)
                }
                .accessibilityLabel("Meeting link, \(CalendarLink.text(url))")
                Spacer(minLength: Design.Space.s8)
                CopyLinkButton(url: url)
            }
            .font(.callout)
            HStack(spacing: Design.Space.s8) {
                Link(destination: url) { Text("Join") }
                    .buttonStyle(.borderedProminent)
                    .tint(Color.brand)
                    .foregroundStyle(Color.onAccent)
                actions.joinAndRecordButton(event, onTrigger: dismiss)
                    .buttonStyle(.bordered)
            }
        }
        .padding(Design.Space.s12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color.brand.opacity(0.08), in: RoundedRectangle(cornerRadius: Design.Radius.card))
    }

    private var actionButtons: some View {
        LazyVGrid(columns: Array(repeating: GridItem(.flexible(), spacing: Design.Space.s8), count: 2),
                  spacing: Design.Space.s8) {
            actions.eventActions(event, onTrigger: dismiss)
        }
        .buttonStyle(CardActionStyle())
    }

    // MARK: - Where

    /// The location, unless it only repeats the link above.
    private var place: String? {
        guard let location = event.location, !location.isEmpty else { return nil }
        return location == event.connectURL?.absoluteString ? nil : location
    }

    private var location: some View {
        CardSection("Location") {
            if let place {
                Label { linked(place) } icon: { Image(systemName: "location") }
            }
            ForEach(Array(event.otherRooms.enumerated()), id: \.offset) { _, room in
                Label { Text(verbatim: room) } icon: { Image(systemName: "door.left.hand.closed") }
            }
        }
    }

    // MARK: - Who

    private var people: some View {
        let guests = event.guests
        let shown = allGuests || guests.count <= Self.guestsShown + 1 ? guests[...] : guests.prefix(Self.guestsShown)
        return CardSection("Guests", count: event.guestTotal) {
            if !event.guestSummary.isEmpty {
                Text(verbatim: event.guestSummary)
                    .font(.caption)
                    .foregroundStyle(Color.textSecondary)
            }
            if let organizer = event.organizer, !guests.contains(where: \.organizer) {
                GuestRow(name: organizer.label, email: organizer.detail, address: organizer.email,
                         tags: tags(organizer: true, optional: false, me: organizer.me), answer: nil)
            }
            ForEach(Array(shown.enumerated()), id: \.offset) { _, guest in
                GuestRow(name: guest.label, email: guest.detail, address: guest.email,
                         tags: tags(organizer: guest.organizer, optional: guest.optional, me: guest.me),
                         answer: GuestAnswer(guest.response))
            }
            if shown.count < guests.count {
                Button("Show All Guests") { allGuests = true }
                    .buttonStyle(.borderless)
            } else if event.guestTotal > guests.count {
                Text("And \(event.guestTotal - guests.count) more, in Google Calendar.")
                    .font(.caption)
                    .foregroundStyle(Color.textSecondary)
            }
            if event.attendeesHidden == true {
                Text("The guest list may be incomplete: Google Calendar does not show all of it.")
                    .font(.caption)
                    .foregroundStyle(Color.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    private func tags(organizer: Bool, optional: Bool, me: Bool) -> String {
        [me ? String(localized: "You") : nil, organizer ? String(localized: "Organizer") : nil,
         optional ? String(localized: "Optional") : nil].compactMap(\.self).joined(separator: " · ")
    }

    // MARK: - What about

    private func about(_ description: String) -> some View {
        let long = description.count > 480 || description.count(where: \.isNewline) >= Self.linesShown
        return CardSection("Description") {
            linked(description)
                .lineLimit(long && !wholeDescription ? Self.linesShown : nil)
            if long {
                Button(wholeDescription ? "Show Less" : "Show More") { wholeDescription.toggle() }
                    .buttonStyle(.borderless)
            }
            if event.descriptionCut == true, wholeDescription || !long {
                Text("The rest is in Google Calendar.")
                    .font(.caption)
                    .foregroundStyle(Color.textSecondary)
            }
        }
    }

    private var attachments: some View {
        CardSection("Attachments") {
            ForEach(Array(event.files.enumerated()), id: \.offset) { _, file in
                Link(destination: file.url) {
                    Label {
                        VStack(alignment: .leading, spacing: 0) {
                            Text(verbatim: file.title).lineLimit(2)
                            Text(verbatim: TextLinks.label(for: file.url))
                                .font(.caption)
                                .foregroundStyle(Color.textSecondary)
                        }
                    } icon: {
                        Image(systemName: "paperclip")
                    }
                }
            }
        }
    }

    private func linked(_ text: String) -> some View {
        Text(TextLinks.attributed(text, allowed: CalendarLink.opens))
            .fixedSize(horizontal: false, vertical: true)
            .textSelection(.enabled)
    }
}

/// The card as the popover of an event on the Mac and the iPad: as tall as what it shows, then it scrolls.
struct CalendarEventPopover: View {
    let event: CalendarEvent
    let actions: CalendarActions
    let dismiss: () -> Void
    @State private var height: CGFloat = 420

    static let width: CGFloat = 360
    static let maxHeight: CGFloat = 560

    var body: some View {
        ScrollView {
            CalendarEventCard(event: event, actions: actions, dismiss: dismiss)
                .padding(Design.Space.s16)
                .onGeometryChange(for: CGFloat.self) { $0.size.height } action: { height = $0 }
        }
        .scrollBounceBehavior(.basedOnSize)
        .frame(width: Self.width, height: min(height, Self.maxHeight))
    }
}

private struct CardSection<Content: View>: View {
    let title: LocalizedStringKey
    let count: Int?
    let content: Content

    init(_ title: LocalizedStringKey, count: Int? = nil, @ViewBuilder content: () -> Content) {
        self.title = title
        self.count = count
        self.content = content()
    }

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            HStack(spacing: Design.Space.s4) {
                Text(title)
                if let count, count > 0 {
                    Text(verbatim: "\(count)").monospacedDigit().foregroundStyle(Color.textSecondary)
                }
            }
            .font(.subheadline.weight(.semibold))
            .accessibilityElement(children: .combine)
            .accessibilityAddTraits(.isHeader)
            content
        }
        .font(.callout)
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

private struct GuestRow: View {
    let name: String
    let email: String?
    let address: String?
    let tags: String
    let answer: GuestAnswer?

    var body: some View {
        HStack(spacing: Design.Space.s8) {
            ContactAvatar(name: name, size: 26)
            VStack(alignment: .leading, spacing: 0) {
                HStack(alignment: .firstTextBaseline, spacing: Design.Space.s4) {
                    Text(verbatim: name).lineLimit(1).truncationMode(.middle)
                    if !tags.isEmpty {
                        Text(verbatim: tags)
                            .font(.caption)
                            .foregroundStyle(Color.textSecondary)
                            .fixedSize()
                    }
                }
                if let email {
                    Text(verbatim: email)
                        .font(.caption)
                        .foregroundStyle(Color.textSecondary)
                        .lineLimit(1)
                        .truncationMode(.middle)
                }
            }
            Spacer(minLength: Design.Space.s4)
            if let answer {
                Image(systemName: answer.symbol)
                    .foregroundStyle(answer.color)
                    .help(answer.label)
                    .accessibilityLabel(answer.label)
            }
        }
        .contentShape(Rectangle())
        .contextMenu {
            if let address {
                Button("Copy Email Address", systemImage: "doc.on.doc") { Clipboard.copy(address) }
            }
        }
        .accessibilityElement(children: .combine)
    }
}

private struct CopyLinkButton: View {
    let url: URL
    @State private var copied = false

    var body: some View {
        Button {
            Clipboard.copy(url.absoluteString)
            copied = true
            Announce.say(String(localized: "Link copied"))
        } label: {
            Label(copied ? "Link Copied" : "Copy Link", systemImage: copied ? "checkmark" : "doc.on.doc")
                .labelStyle(.iconOnly)
                .contentTransition(.symbolEffect(.replace))
        }
        .buttonStyle(.borderless)
        .help("Copy Link")
        .task(id: copied) {
            guard copied else { return }
            try? await Task.sleep(for: .seconds(2))
            copied = false
        }
    }
}

/// An action of the card: a quiet button as wide as its column.
private struct CardActionStyle: ButtonStyle {
    @Environment(\.isEnabled) private var isEnabled

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.callout)
            .lineLimit(1)
            .foregroundStyle(isEnabled ? Color.textPrimary : Color.textTertiary)
            .padding(.horizontal, Design.Space.s12)
            #if os(iOS)
            .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
            #else
            .frame(maxWidth: .infinity, minHeight: 30, alignment: .leading)
            #endif
            .background(Color.hairline.opacity(configuration.isPressed ? 1 : 0.6),
                        in: RoundedRectangle(cornerRadius: Design.Radius.card))
            .contentShape(RoundedRectangle(cornerRadius: Design.Radius.card))
    }
}

/// An answer to an invitation, as the server words it.
enum GuestAnswer: String {
    case accepted
    case maybe
    case declined
    case none = "not answered"

    init?(_ response: String?) {
        guard let response, let answer = GuestAnswer(rawValue: response) else { return nil }
        self = answer
    }

    var symbol: String {
        switch self {
        case .accepted: "checkmark.circle.fill"
        case .maybe: "questionmark.circle.fill"
        case .declined: "xmark.circle.fill"
        case .none: "circle.dashed"
        }
    }

    var color: Color {
        switch self {
        case .accepted: .brand
        case .maybe: .warning
        case .declined: .danger
        case .none: .textSecondary
        }
    }

    var label: String {
        switch self {
        case .accepted: String(localized: "Accepted")
        case .maybe: String(localized: "Maybe")
        case .declined: String(localized: "Declined")
        case .none: String(localized: "Not answered")
        }
    }

    var ofOperator: String {
        switch self {
        case .accepted: String(localized: "You accepted")
        case .maybe: String(localized: "You answered maybe")
        case .declined: String(localized: "You declined")
        case .none: String(localized: "You have not answered")
        }
    }
}
