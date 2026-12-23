import Foundation

/// How much of a spoken reply was heard when it was cut (docs/app-api.md §6.5): the server keeps it with the answer, so
/// the instance knows what the operator heard and what is only written in the chat.
public struct HeardReply: Sendable, Equatable {
    public enum Why: String, Sendable, Codable { case speech, stop, end, sound }

    /// `sound`: nobody cut it, the sound broke off. The reply, by its stream's `reply` id.
    public var reply: String
    public var why: Why
    /// The markdown of the earlier steps' sentences played to their end, a blank line between steps.
    public var before = ""
    /// The same, of the step being spoken: a prefix of its text.
    public var heard = ""
    /// The sentence that was playing ("" between two), and its part estimated as heard ("" when it cannot be told).
    public var cut = ""
    public var cutHeard = ""

    public init(reply: String, why: Why, before: String = "", heard: String = "", cut: String = "", cutHeard: String = "") {
        self.reply = reply
        self.why = why
        self.before = before
        self.heard = heard
        self.cut = cut
        self.cutHeard = cutHeard
    }
}

/// What the replies had to say aloud, sentence by sentence, and how far each got: from it, what was heard of each when
/// the speech is cut. What counts is what was played, never what was generated or queued.
struct SpokenRecord: Sendable {
    private struct Piece: Sendable {
        var id: Int
        var reply: String
        var step: Int
        var source: String
        var played = false
    }

    private var pieces: [Piece] = []
    /// The utterance begun and not finished, as the callbacks told.
    private var playing: Int?

    mutating func queued(id: Int, reply: String, step: Int, source: String) {
        // A reply heard whole is of no use any more, once another speaks.
        if let last = pieces.last, last.reply != reply {
            let unheard = Set(pieces.filter { !$0.played }.map(\.reply))
            pieces.removeAll { !unheard.contains($0.reply) }
        }
        pieces.append(Piece(id: id, reply: reply, step: step, source: source))
    }

    /// The replies with a sentence in `lost`, all of them over: told once.
    mutating func lost(_ lost: Set<Int>) -> [HeardReply] {
        let replies = Set(pieces.filter { lost.contains($0.id) }.map(\.reply))
        guard !replies.isEmpty, pieces.allSatisfy(\.played), let last = pieces.last else { return [] }
        return cut(why: .sound, position: SpeechPosition(id: last.id, fraction: nil, lost: lost), running: nil)
    }

    mutating func started(_ id: Int) { playing = id }

    mutating func finished(_ id: Int) {
        if playing == id { playing = nil }
        if let index = pieces.firstIndex(where: { $0.id == id }) { pieces[index].played = true }
    }

    /// The speech is cut: what was heard of every reply not heard whole, and of `running`, which may have more to come.
    /// `position`: where the output is, ahead of its callbacks, which may still be on their way here.
    mutating func cut(why: HeardReply.Why, position: SpeechPosition?, running: String?) -> [HeardReply] {
        defer { pieces.removeAll(); playing = nil }
        let current = position?.id ?? playing
        if let position {
            for index in pieces.indices {
                let id = pieces[index].id
                if id < position.id || id == position.id && position.fraction == 1 { pieces[index].played = true }
                if position.lost.contains(id) { pieces[index].played = false }
            }
        }
        var replies: [String] = []
        for reply in pieces.map(\.reply) + (running.map { [$0] } ?? []) where !replies.contains(reply) { replies.append(reply) }
        return replies.compactMap { reply in
            var own = pieces.filter { $0.reply == reply }
            guard reply == running || own.contains(where: { !$0.played }) else { return nil }
            var out = HeardReply(reply: reply, why: why)
            // What was heard ends at the first sentence not played whole, though a later one was: a gap cannot be told.
            let gap = own.firstIndex { !$0.played }
            if let gap { for index in own.indices where index > gap { own[index].played = false } }
            let next = gap.map { own[$0] }
            let cut = next.flatMap { $0.id == current || position?.lost.contains($0.id) == true ? $0 : nil }
            let step = next?.step ?? own.last?.step ?? 0
            let steps = Dictionary(grouping: own.filter(\.played), by: \.step).mapValues { $0.map(\.source).joined() }
            out.heard = steps[step] ?? ""
            out.before = steps.keys.filter { $0 < step }.sorted().compactMap { steps[$0] }
                .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }.joined(separator: "\n\n")
            if let cut {
                out.cut = cut.source
                if cut.id == position?.id, let fraction = position?.fraction { out.cutHeard = Self.words(of: cut.source, upTo: fraction) }
            }
            return out
        }
    }

    /// The first words of `source`, as many as `fraction` of its length covers whole. A link's address is not said, so
    /// it takes no time.
    static func words(of source: String, upTo fraction: Double) -> String {
        if fraction >= 1 { return source }
        var silent = 0, address = false
        let said = source.indices.map { index in           // characters said up to each one
            if source[index...].hasPrefix("](") { address = true }
            if address { silent += 1 }
            if source[index] == ")" { address = false }
            return source.distance(from: source.startIndex, to: index) + 1 - silent
        }
        let limit = Int(Double(source.count - silent) * max(0, fraction))
        var end = source.startIndex, index = source.startIndex, count = 0, place = 0
        while index < source.endIndex, count <= limit {
            if source[index].isWhitespace, index > source.startIndex, !source[source.index(before: index)].isWhitespace {
                end = index
            }
            count = said[place]
            place += 1
            index = source.index(after: index)
        }
        return String(source[..<end])
    }
}
