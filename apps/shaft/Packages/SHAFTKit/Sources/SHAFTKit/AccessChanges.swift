public enum AccessChanges {
    public enum MailMode: Hashable, Sendable {
        case off, labels, all
    }

    public enum DriveReach: Hashable, Sendable {
        case off, own, all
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

    public static func chat(alias: String, on: Bool) -> [AccessGrant] {
        [.chat(alias: alias, action: on ? "grant" : "revoke")]
    }

    private static func mailChange(_ grant: AccessResponse.MailGrant, action: String,
                                   writable: Bool = false) -> AccessGrant {
        if grant.isWholeMailbox {
            return .mailAll(alias: grant.account, action: action, writable: writable)
        }
        return .mail(alias: grant.account, label: grant.label, action: action, writable: writable)
    }
}
