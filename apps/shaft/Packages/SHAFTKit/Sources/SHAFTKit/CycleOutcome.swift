import Foundation

/// How a finished cycle went, in one mark the Cycles panel shows: the judge's verdict when there is one, otherwise the
/// instance's own claim, said as a claim ("says done, unchecked") so it never reads as verified.
public enum CycleOutcome: Equatable, Sendable {
    /// Checked by a judge: `yes`, `partial` or `no`.
    case judged(Verdict)
    /// No verdict: the instance's own claim (`yes`, `partial` or `no`), not checked.
    case claimed(Verdict)
    /// A cycle with no finish, or a claim outside yes / partial / no.
    case unfinished
    /// Not a work cycle (sleep, reflection): no outcome to show.
    case none

    public enum Verdict: String, Sendable { case yes, partial, no }

    public init(kind: String, claim: String?, verdict: String?) {
        guard kind == "cycle" else { self = .none; return }
        if let verdict = verdict.flatMap(Verdict.init(rawValue:)) {
            self = .judged(verdict)
        } else if let claim = claim.flatMap(Verdict.init(rawValue:)) {
            self = .claimed(claim)
        } else {
            self = .unfinished
        }
    }

    public init(_ row: CycleRow) { self.init(kind: row.kind, claim: row.claim, verdict: row.verdict) }

    /// The words on the mark.
    public var label: String {
        switch self {
        case .judged(.yes): "Done"
        case .judged(.partial): "Partly done"
        case .judged(.no): "Not done"
        case .claimed(.yes): "Says done, unchecked"
        case .claimed(.partial): "Says partly done, unchecked"
        case .claimed(.no): "Says not done"
        case .unfinished: "Did not finish"
        case .none: ""
        }
    }

    /// The SF Symbol beside it.
    public var symbol: String {
        switch self {
        case .judged(.yes): "checkmark.circle.fill"
        case .judged(.partial), .claimed(.partial): "circle.lefthalf.filled"
        case .judged(.no), .claimed(.no), .unfinished: "xmark.circle"
        case .claimed(.yes): "checkmark.circle"
        case .none: ""
        }
    }

    /// Whether it needs the reader's eye: anything short of done, checked or claimed.
    public var fellShort: Bool {
        switch self {
        case .judged(.partial), .judged(.no), .claimed(.partial), .claimed(.no), .unfinished: true
        default: false
        }
    }
}

/// Plain words for the Cycles panel's header lines, shared so the apps and their tests say the same thing.
public enum CycleWords {
    public static func episode(_ detail: CycleDetail) -> String {
        let stamp = detail.id.prefix(16).replacingOccurrences(of: "T", with: " ")
        return "\(detail.kind) of \(stamp)"
    }

    public static func feedbackQuote(_ detail: CycleDetail) -> String {
        let goal = (detail.planned?.goal ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        return "About your \(episode(detail))" + (goal.isEmpty ? "" : ": " + String(goal.prefix(200)))
    }

    public static func readable(_ detail: CycleDetail) -> String {
        guard detail.kind == "cycle" else { return RenderedText.plain(detail.content ?? "nothing recorded") }
        let judge = detail.result?.judgeError.isEmpty == true ? detail.result?.judge : nil
        let first = judge?.firstError?.trimmingCharacters(in: .whitespacesAndNewlines)
        let reasoning = judge?.reasoning?.trimmingCharacters(in: .whitespacesAndNewlines)
        let firstError = first.flatMap { $0.isEmpty || $0 == reasoning ? nil : "First error: \($0)" }
        return sections([
            ("Goal", [detail.planned?.goal ?? "No goal recorded"]),
            ("What happened", [detail.did.whatHappened]),
            ("Why, says the judge", [reasoning, firstError]),
            ("Then", [detail.left?.nextAction?.action]),
            ("Predictions", detail.planned?.predictions ?? []),
            ("Attention", detail.planned?.attention ?? []),
            ("Surprises", detail.result?.surprises ?? []),
            ("Doubts", detail.result?.doubts ?? []),
            ("Unfinished", detail.left?.unfinished ?? []),
        ])
    }

    public static func readable(_ plan: CyclePlan) -> String {
        let tasks = switch plan.queue.state {
        case "none": ["no task queue"]
        case "unreadable": [plan.queue.error]
        default: plan.queue.rows.isEmpty ? ["no open tasks"] : plan.queue.rows.map(\.task)
        }
        let goals = plan.goalsError.isEmpty ? plan.goals : plan.goalsError
        let improvement = plan.improvementError.isEmpty ? plan.improvement?.text : plan.improvementError
        return sections([
            ("Left unfinished", plan.unfinished.isEmpty ? ["nothing recorded"] : plan.unfinished),
            ("Its next step", [plan.nextStep?.action, plan.nextStep?.reviseIf.flatMap {
                $0.isEmpty ? nil : "Revise if: \($0)"
            }]),
            ("Task queue", tasks),
            ("Projects", (plan.projects?.rows ?? []).flatMap { [$0.name, $0.evidence, "Done means: \($0.success)"] }),
            ("Goals", [goals.isEmpty ? "nothing recorded" : goals]),
            ("Improvement plan", [improvement ?? "no improvement plan recorded"]),
        ])
    }

    private static func sections(_ parts: [(String, [String?])]) -> String {
        parts.compactMap { title, values in
            let lines = values.compactMap { value -> String? in
                guard let value else { return nil }
                let plain = RenderedText.plain(value).trimmingCharacters(in: .whitespacesAndNewlines)
                return plain.isEmpty ? nil : plain
            }
            return lines.isEmpty ? nil : ([title] + lines).joined(separator: "\n")
        }.joined(separator: "\n\n")
    }

    /// "Today", "Yesterday", or "Fri 28 Nov" for a plain server date (`YYYY-MM-DD`), read without a time zone shift.
    public static func day(_ date: String, today: Date = Date(), calendar: Calendar = .current) -> String {
        let parser = DateFormatter()
        parser.locale = Locale(identifier: "en_US_POSIX")
        parser.timeZone = calendar.timeZone
        parser.dateFormat = "yyyy-MM-dd"
        guard let day = parser.date(from: date) else { return date }
        if calendar.isDate(day, inSameDayAs: today) { return "Today" }
        if let yesterday = calendar.date(byAdding: .day, value: -1, to: today),
           calendar.isDate(day, inSameDayAs: yesterday) { return "Yesterday" }
        let out = DateFormatter()
        out.locale = Locale(identifier: "en_GB")
        out.timeZone = calendar.timeZone
        let sameYear = calendar.component(.year, from: day) == calendar.component(.year, from: today)
        out.dateFormat = sameYear ? "EEE d MMM" : "EEE d MMM yyyy"
        return out.string(from: day)
    }

    /// "33 cycles · 3 you asked · 5 sent to you · 1 fell short": only the parts that are not zero after the total.
    public static func counts(_ c: CycleDay.Counts) -> String {
        var parts = ["\(c.cycles) \(c.cycles == 1 ? "cycle" : "cycles")"]
        if c.forYou > 0 { parts.append("\(c.forYou) you asked") }
        if let sent = c.delivered, sent > 0 { parts.append("\(sent) sent to you") }
        if let short = c.fellShort, short > 0 { parts.append("\(short) fell short") }
        return parts.joined(separator: " · ")
    }

    /// When the scheduler looks next, from `plan.check`: "Next check at 11:30", "Next check now", "Paused by you",
    /// "No timed checks".
    public static func nextCheck(_ check: CyclePlan.Check) -> String {
        if check.paused || check.next == "paused" { return "Paused: no cycles until you resume it" }
        switch check.next {
        case "due": return "Next check now"
        case "never": return "No timed checks"
        case "", "unknown": return "Next check unknown"
        default: return "Next check at \(check.next)"
        }
    }
}
