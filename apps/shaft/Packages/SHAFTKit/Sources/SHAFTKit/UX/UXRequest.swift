import Foundation

enum UXRequest {
    private static let noticedMs = 250

    // Literal path components used by APIClient and its route extensions.
    private static let words = Set("""
    accept access account allow answer apple-reminders approvals approve artifacts assign audio autonomy away block browser calendar
    calendars cancel car card changelog chat chat-models chats check chunk clear clients clip close comment commitments confirm contacts
    complete context cowork create cycles decline decision decision-edit decision-remove deck delete dismiss doc docs document documents
    drives drop edit end favorite feedback feed file finish forget from google groups heard heartbeat hello ignore
    image instance instances instructions invite key keys labels latest link local location log login mail-draft mailbox
    map meetings messages messengers model models move mute new notes open orders overreach overwritten page pair pause
    person person-edit person-remove pin plan position proposal-accept proposal-dismiss proposals provider push question
    question-edit question-remove raw react read receipts recycle register reject reinvite remarkable reminders rename
    remove reopen replaced-remove report reprocess requeue restart restore results resume reveal save scheduler screen search secret secrets seen send server snooze
    service services settings setup share signal sort source source-remove speakers speech state status stop stream suggest
    suggestion supervisor telegram thread threads topics transcribe transcript.md transcript.txt unblock uncycle unpair unqueue
    unread upcoming update upload urgent-alerts usage usual version versions voice voices waiting waits warm widgets word work work-group
    """.split(whereSeparator: \.isWhitespace))

    // These routes take identifiers even when one happens to spell a route word.
    private static let identifierAfter: Set<Substring> = [
        "access", "artifacts", "calendar", "chat-models", "chats", "commitments", "docs", "feedback", "from",
        "google", "keys", "map", "messengers", "notes", "orders", "plan", "receipts", "settings", "usage", "voice",
        "waits", "work-group",
    ]

    static func event(method: String, path: String, ms: Int, status: Int?, bytes: Int)
        -> (name: String, fields: KeyValuePairs<UXWord, UXValue>)? {
        guard ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"].contains(method) else { return nil }
        let parts = path.split(separator: "?", maxSplits: 1, omittingEmptySubsequences: false)
        guard let route = parts.first, route.hasPrefix("/app/v1/") else { return nil }
        let segments = route.dropFirst("/app/v1/".count).split(separator: "/")
        guard let root = segments.first, root != "ux" else { return nil }

        var feed = false
        var held = false
        var since = false
        var page = false
        if let query = parts.dropFirst().first, method == "GET" {
            for item in query.split(separator: "&") {
                if item.hasPrefix("wait=") {
                    feed = true
                    held = (Int(item.dropFirst(5)) ?? 0) > 0
                }
                if item.hasPrefix("since=") { since = true }
                if item.hasPrefix("page=") { page = true }
            }
        }
        let failed = status.map { !(200..<300).contains($0) && $0 != 304 } ?? true
        let periodic = method == "GET" && (feed || since || ["waiting", "unread", "heartbeat"].contains(root))
        // Held open by the server until something changes, or (screen/work) until there is something to look at.
        let waiting = held && (since || route == "/app/v1/screen/work")
        guard failed || !periodic || (!waiting && ms > 1_000) else { return nil }
        // The app asks for something every few seconds: what comes back at once is nothing the operator waited for.
        guard failed || method != "GET" || ms >= noticedMs else { return nil }

        let slots = identifiers(in: segments, method: method, feed: feed, page: page)
        var name = method + " "
        for (index, segment) in segments.enumerated() {
            let identifier = slots.contains(index) || (index > 0 && root == "file")
            let component = !identifier && words.contains(segment) ? segment : "*"
            guard name.utf8.count + 1 + component.utf8.count <= 80 else { break }
            name += "/" + component
        }
        let kb = Double(max(0, bytes)) / 1024
        if let status {
            return (name, ["status": .int(status), "failed": .flag(failed), "kb": .number(kb)])
        }
        return (name, ["failed": .flag(true), "kb": .number(kb)])
    }
    private static func identifiers(in route: [Substring], method: String, feed: Bool, page: Bool) -> Set<Int> {
        let root = route[0]
        if route.count < 2 { return [] }
        let action = route[1]
        switch root {
        case "approvals", "contacts", "instances", "reminders", "services":
            if route.count < 3 { return [] }
            if root == "contacts", route.count >= 4 { return [1, 3] }
            return [1]
        case "chat":
            if feed, route.count == 3 { return [1, 2] }
            if route.count >= 4, route[2] != "voice" { return [1, 2] }
            return [1]
        case "cycles", "work": return [1, 2]
        case "google": return route.count == 2 && action == "clients" ? [] : [1]
        case "meetings": return route.count == 2 && action == "upcoming" && method == "GET" && !page ? [] : [1, 3]
        case "setup":
            if ["autonomy", "hello"].contains(action) { return [2] }
            return action == "telegram" ? [3] : []
        case "speakers": return [1]
        case "threads": return route.count >= 5 && route[2] == "groups" ? [1, 3] : [1]
        case "urgent-alerts": return [1, 3]
        case "voices": return [1, 3]
        default: return identifierAfter.contains(root) ? [1] : []
        }
    }

}
