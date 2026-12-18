/// A tab's custom icon, stored with the tab so pinned pages can be told apart.
public struct TabIcon: Codable, Hashable, Sendable {
    public var symbol: String
    public var tint: Tint?

    public init(symbol: String, tint: Tint? = nil) {
        self.symbol = symbol
        self.tint = tint
    }

    public enum Tint: String, Codable, CaseIterable, Sendable {
        case blue, green, orange, red, purple, pink, teal, yellow
    }

    private enum CodingKeys: String, CodingKey {
        case symbol, tint
    }

    /// Keep a saved tab readable when a newer version has added symbols or tints.
    public init(from decoder: Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        symbol = try values.decode(String.self, forKey: .symbol)
        tint = try? values.decode(Tint.self, forKey: .tint)
    }

    /// A small palette of distinct shapes, with names for search and VoiceOver.
    public static let groups: [(name: String, symbols: [(symbol: String, label: String)])] = [
        ("Work", [
            ("briefcase.fill", "Briefcase"),
            ("chart.bar.fill", "Chart"),
            ("folder.fill", "Folder"),
            ("laptopcomputer", "Laptop"),
            ("hammer.fill", "Hammer"),
            ("gearshape.fill", "Settings"),
            ("tray.full.fill", "Inbox"),
            ("checkmark.seal.fill", "Verified"),
            ("target", "Target"),
            ("wrench.and.screwdriver.fill", "Tools"),
        ]),
        ("Money", [
            ("dollarsign.circle.fill", "Dollar"),
            ("eurosign.circle.fill", "Euro"),
            ("banknote.fill", "Cash"),
            ("creditcard.fill", "Card"),
            ("wallet.pass.fill", "Wallet"),
            ("building.columns.fill", "Bank"),
            ("cart.fill", "Cart"),
            ("tag.fill", "Price"),
            ("chart.pie.fill", "Budget"),
            ("percent", "Percent"),
        ]),
        ("Writing", [
            ("doc.text.fill", "Document"),
            ("book.fill", "Book"),
            ("pencil", "Pencil"),
            ("note.text", "Note"),
            ("bookmark.fill", "Bookmark"),
            ("newspaper.fill", "News"),
            ("envelope.fill", "Mail"),
            ("bubble.left.fill", "Chat"),
            ("text.quote", "Quote"),
            ("list.bullet", "List"),
        ]),
        ("Time", [
            ("calendar", "Calendar"),
            ("clock.fill", "Clock"),
            ("alarm.fill", "Alarm"),
            ("timer", "Timer"),
            ("hourglass", "Hourglass"),
            ("stopwatch.fill", "Stopwatch"),
            ("bell.fill", "Reminder"),
            ("sun.max.fill", "Sun"),
            ("moon.fill", "Moon"),
            ("flag.fill", "Deadline"),
        ]),
        ("People and places", [
            ("person.fill", "Person"),
            ("person.2.fill", "Team"),
            ("house.fill", "Home"),
            ("building.2.fill", "Office"),
            ("mappin.circle.fill", "Place"),
            ("globe.americas.fill", "World"),
            ("airplane", "Flight"),
            ("car.fill", "Car"),
            ("location.fill", "Location"),
            ("heart.fill", "Heart"),
        ]),
        ("Things and signs", [
            ("star.fill", "Star"),
            ("bolt.fill", "Bolt"),
            ("flame.fill", "Fire"),
            ("lightbulb.fill", "Idea"),
            ("key.fill", "Key"),
            ("lock.fill", "Lock"),
            ("shippingbox.fill", "Box"),
            ("exclamationmark.triangle.fill", "Warning"),
            ("leaf.fill", "Leaf"),
            ("gift.fill", "Gift"),
        ]),
    ]
}
