import Foundation

/// The text shared by the conversation header and the instance's Main row.
public enum ConversationLabels {
    public static func mainSubline(_ row: InstanceRow, main: FromRow?, pendingNotes: Int) -> String {
        // A topic thread replying must not replace Main's preview.
        let replying = main?.state.map { $0 == "replying" } ?? row.replying
        if replying { return String(localized: "replying…") }
        if pendingNotes > 0 { return String(localized: "☾ \(pendingNotes) for next cycle") }
        return main?.line ?? row.line
    }

    /// The title's second line. `working`: the goal of the cycle running (`brief.now`), said after the state so what it
    /// works on reads at a glance; not while replying.
    public static func header(instance: String, state: String, replying: Bool, inThread: Bool,
                              working: String? = nil) -> String {
        var status = replying ? String(localized: "replying") : state
        if !replying, let working, !working.isEmpty { status += " · \(working)" }
        return inThread ? "\(instance) · \(status)" : status
    }

    /// What the title's second line adds while the instance waits on the operator for something (Waiting for you).
    public static func waiting(_ count: Int) -> String {
        count == 1 ? String(localized: "1 waiting for you") : String(localized: "\(count) waiting for you")
    }
}
