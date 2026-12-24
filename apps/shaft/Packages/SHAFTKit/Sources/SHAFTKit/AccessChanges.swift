public enum AccessChanges {
    public enum MailMode: Hashable, Sendable {
        case off, labels, all
    }

    public enum DriveReach: Hashable, Sendable {
        case off, own, all
    }

    public static func messenger(app: AccessResponse.Messenger, id: String? = nil, on: Bool) -> [AccessGrant] {
        let held = id.map { id in app.chats.contains { $0.id == id } } ?? app.all
        guard held != on else { return [] }
        return [.messenger(app: app.app, id: id, action: on ? "grant" : "revoke")]
    }

    public static func appleReminders(_ access: AppleRemindersAccess, id: String? = nil, on: Bool) -> [AccessGrant] {
        let held = id.map { id in access.lists.contains { $0.id == id && $0.granted } } ?? access.all
        guard held != on else { return [] }
        let action = on ? "grant" : "revoke"
        return [id.map { .appleReminders(id: $0, action: action) } ?? .appleRemindersAll(action: action)]
    }

    public static func mailMode(alias: String, current: AccessResponse) -> MailMode {
        let held = current.mail.filter { $0.account == alias }
        if held.contains(where: \.isWholeMailbox) { return .all }
        return held.isEmpty ? .off : .labels
    }

    public static func mailDraftsOn(alias: String, current: AccessResponse) -> Bool {
        current.mail.contains { $0.account == alias && $0.draft }
    }

    public static func mailMode(alias: String, to mode: MailMode, current: AccessResponse,
                                writableWhenEmpty: Bool = false) -> [AccessGrant] {
        let held = current.mail.filter { $0.account == alias }
        switch mode {
        case .off:
            return held.map { mailChange($0, action: "revoke") }
        case .labels:
            return held.filter(\.isWholeMailbox).map { mailChange($0, action: "revoke") }
        case .all:
            let writable = held.isEmpty ? writableWhenEmpty : held.contains(where: \.draft)
            let whole = held.first(where: \.isWholeMailbox)
            let grant: [AccessGrant] = whole?.draft == writable ? [] : [.mailAll(alias: alias, writable: writable)]
            return grant + held.filter { !$0.isWholeMailbox }.map { mailChange($0, action: "revoke") }
        }
    }

    public static func mailDrafts(alias: String, on: Bool, current: AccessResponse) -> [AccessGrant] {
        current.mail.filter { $0.account == alias && $0.draft != on }.map {
            mailChange($0, action: on ? "grant" : "revoke", writable: true)
        }
    }

    public static func mailLabel(alias: String, label: String, on: Bool, current: AccessResponse,
                                 writableWhenEmpty: Bool = false) -> [AccessGrant] {
        let held = current.mail.filter { $0.account == alias }
        guard held.contains(where: { !$0.isWholeMailbox && $0.label == label }) != on else { return [] }
        let writable = held.isEmpty ? writableWhenEmpty : held.contains(where: \.draft)
        return [.mail(alias: alias, label: label, action: on ? "grant" : "revoke", writable: on && writable)]
    }

    public static func calendar(alias: String, id: String, on: Bool, writable: Bool,
                                current: AccessResponse) -> [AccessGrant] {
        let held = current.calendar.first { $0.account == alias && $0.calendar == id }
        if !on {
            return held == nil ? [] : [.calendar(alias: alias, id: id, writable: false, action: "revoke")]
        }
        if held?.write == writable { return [] }
        if held?.write == true { return [.calendarWriteRevoked(alias: alias, id: id)] }
        return [.calendar(alias: alias, id: id, writable: writable)]
    }

    public static func driveReach(alias: String, current: AccessResponse) -> DriveReach {
        guard let held = current.drive.first(where: { $0.account == alias }) else { return .off }
        return held.reach == "all" ? .all : .own
    }

    public static func drive(alias: String, reach: DriveReach, current: AccessResponse) -> [AccessGrant] {
        guard driveReach(alias: alias, current: current) != reach else { return [] }
        return [.drive(alias: alias, all: reach == .all, action: reach == .off ? "revoke" : "grant")]
    }

    public static func docs(alias: String, current: AccessResponse) -> [AccessResponse.DocGrant] {
        (current.docs ?? []).filter { $0.account == alias }
    }

    public static func document(alias: String, linkOrID: String, on: Bool) -> AccessGrant {
        AccessGrant(grant: "docs", action: on ? "grant" : "revoke", alias: alias, what: linkOrID)
    }

    public static func chat(alias: String, on: Bool) -> [AccessGrant] {
        [.chat(alias: alias, action: on ? "grant" : "revoke")]
    }

    public static func chatDraftsOn(alias: String, current: AccessResponse) -> Bool {
        current.chat.contains { $0.account == alias && $0.send == true }
    }

    /// Chat drafts the operator sends: on grants reading too; off keeps reading.
    public static func chatDrafts(alias: String, on: Bool, current: AccessResponse) -> [AccessGrant] {
        guard chatDraftsOn(alias: alias, current: current) != on else { return [] }
        return [.chat(alias: alias, action: on ? "grant" : "revoke", writable: true)]
    }

    public static func chatSignedOn(alias: String, current: AccessResponse) -> Bool {
        current.chat.contains { $0.account == alias && $0.signed == true }
    }

    public static func chatSigned(alias: String, on: Bool, current: AccessResponse) -> [AccessGrant] {
        guard chatSignedOn(alias: alias, current: current) != on else { return [] }
        return [.chatSigned(alias: alias, action: on ? "grant" : "revoke")]
    }

    /// The accounts to show: those signed in, then any alias that still holds a grant though it is no longer signed in
    /// (address empty), so that grant stays visible and can be revoked.
    public static func accounts(current: AccessResponse) -> [AccessResponse.GoogleAccount] {
        let signedIn = Set(current.googleAccounts.map(\.alias))
        let held = current.mail.map(\.account) + current.calendar.map(\.account) + current.drive.map(\.account)
            + (current.docs ?? []).map(\.account) + current.chat.map(\.account) + (current.meetings ?? []).map(\.account)
        let orphans = Set(held).subtracting(signedIn).sorted()
        return current.googleAccounts + orphans.map { AccessResponse.GoogleAccount(alias: $0, address: "", scopes: []) }
    }

    /// What one Google account grants, as short parts in the order its rows show them (Mail, Calendar, Drive, Docs, Chat,
    /// Meetings); empty when it grants nothing. The account card's header line, open or folded.
    public static func summary(alias: String, current: AccessResponse) -> [String] {
        var parts: [String] = []
        let mail = current.mail.filter { $0.account == alias }
        if !mail.isEmpty {
            let labels = mail.filter { !$0.isWholeMailbox }.count
            let base = mail.contains(where: \.isWholeMailbox) ? "Whole mailbox"
                : labels == 1 ? "Mail: 1 label" : "Mail: \(labels) labels"
            parts.append(mail.contains(where: \.draft) ? base + " + drafts" : base)
        }
        let calendars = current.calendar.filter { $0.account == alias }
        if !calendars.isEmpty {
            let base = calendars.count == 1 ? "1 calendar" : "\(calendars.count) calendars"
            parts.append(calendars.contains(where: \.write) ? base + " (can change events)" : base)
        }
        switch driveReach(alias: alias, current: current) {
        case .off: break
        case .own: parts.append("Drive: its own files")
        case .all: parts.append("Drive: also shared files")
        }
        let documents = docs(alias: alias, current: current).count
        if documents > 0 {
            parts.append(documents == 1 ? "changes to 1 document" : "changes to \(documents) documents")
        }
        if current.chat.contains(where: { $0.account == alias }) {
            parts.append(chatDraftsOn(alias: alias, current: current) ? "Google Chat + drafts" : "Google Chat")
        }
        if current.meetings?.contains(where: { $0.account == alias }) == true { parts.append("Meetings") }
        return parts
    }

    private static func mailChange(_ grant: AccessResponse.MailGrant, action: String,
                                   writable: Bool = false) -> AccessGrant {
        if grant.isWholeMailbox {
            return .mailAll(alias: grant.account, action: action, writable: writable)
        }
        return .mail(alias: grant.account, label: grant.label, action: action, writable: writable)
    }
}
