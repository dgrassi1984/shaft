import Foundation

/// Tells the instance's own voice, leaking into the microphone past echo cancellation, from the operator's.
///
/// The leak has two marks together: it says the words being played, and it says them while they are played. The operator
/// repeating words just heard says them later; the operator talking over the speech says other words. So neither is
/// held back, and the microphone is never closed while the instance speaks.
struct SpokenTimeline: Sendable {
    private struct Utterance: Sendable {
        var id: Int
        var text: String
        /// `at`: characters said before it.
        var words: [(text: String, at: Double, isValue: Bool)]
        var length: Double
        var start: TimeInterval
        var end: TimeInterval?
        /// When it was held, each time.
        var pauses: [ClosedRange<TimeInterval>] = []
        /// How long it was held in all.
        var held: TimeInterval { pauses.reduce(0) { $0 + $1.upperBound - $1.lowerBound } }

        /// When it had played for `from` to `to` seconds. A hold in between splits it: nothing was played then.
        func times(from: TimeInterval, to: TimeInterval) -> [ClosedRange<TimeInterval>] {
            var from = start + from, to = start + to, ranges: [ClosedRange<TimeInterval>] = []
            for pause in pauses {
                guard to >= pause.lowerBound else { break }     // right at the hold: before it or after it
                let long = pause.upperBound - pause.lowerBound
                if from <= pause.lowerBound {
                    ranges.append(from...pause.lowerBound)
                    from = pause.upperBound
                } else {
                    from += long
                }
                to += long
            }
            return ranges + [from...max(from, to)]
        }
    }

    /// A word of its own and when it may have been played.
    private struct Played {
        var text: String
        var times: [ClosedRange<TimeInterval>]
        /// How closely that is known, holds left out.
        var spread: TimeInterval
        /// A number, a day, a name, a command…: another word in its place is a correction (`isYoursAlways`).
        var isValue: Bool

        /// Said when this was playing, with the time a leak takes to be heard.
        func isHeard(in said: ClosedRange<TimeInterval>) -> Bool {
            times.contains {
                said.upperBound >= $0.lowerBound - SpokenTimeline.earliest
                    && said.lowerBound <= $0.upperBound + SpokenTimeline.latest
            }
        }
        /// From this being played to `at`, by the nearest of its times.
        func lag(at: TimeInterval) -> TimeInterval {
            times.map { at - ($0.lowerBound + $0.upperBound) / 2 }.min { abs($0) < abs($1) } ?? 0
        }
    }

    struct Match: Equatable {
        /// Words heard, and those of them that match what was playing when they were heard.
        var words = 0, matched = 0
        /// How many of the first words heard are its own, in a row: yours may follow.
        var leading = 0
        /// The first word alone is known closely enough to be its own (`loneSpread`).
        var leadsForSure = false
        /// The last word heard is not one that was playing, and is a command ("stop", "add") or, once the result is final,
        /// a word people interrupt with: a volatile "no" may be the start of "nove".
        var endsInCommand = false
        /// From a word being played to being heard, in the middle of the matched ones.
        var lag: TimeInterval?
        /// Words outside the matched subsequence, and the longest consecutive run of them, its own misheard left out.
        var others: [String] = []
        /// Those of them that are not the beginning or the end of a longer word playing then either: how a leak is often
        /// misheard ("mor" for "morbido"). A word people interrupt with, or a number, always counts.
        var strangers: [String] = []
        /// Those that may be the same word being played, though it is not known closely enough when it was.
        var doubtful: Set<String> = []
        var longestOther = 0
        var otherIndices: [Int] = []
        /// Those of them that are its own words misheard (`misheard`).
        var garbled: Set<Int> = []

        /// One of the others is surely not its own: heard before or after all of its own (a correction comes last), or one
        /// that changes what was said (`isYoursAlways`, `SpokenValues`), in either's words.
        var hasYours = false

        /// Its own voice: every word matched or misheard, or one wrong in four or more, between its own (a leak is faint).
        var isEcho: Bool {
            matched > 0 && !endsInCommand
                && (matched + garbled.count == words || words >= 4 && words - matched == 1 && !hasYours)
        }
    }

    private var utterances: [Utterance] = []
    /// Seconds this voice takes for a character, once an utterance was heard whole.
    private var pace: Double?
    /// The speech is held since then.
    private var heldAt: TimeInterval?

    /// A usual pace, and how far from it a voice not heard yet may be; a known one varies less.
    static let usualPace = 0.07, unknownSpread = 1.4, knownSpread = 1.15
    /// A word is heard at most this long after it is played (the way out through Bluetooth, the way in), and this much
    /// before it (the time an utterance began is not exact).
    static let latest: TimeInterval = 0.7, earliest: TimeInterval = 0.2
    /// The transcriber's results come this late at most: what was played before is of no use any more.
    static let kept: TimeInterval = 15
    /// A word heard alone is its own only when it is known this closely when it was played: a lone word interrupts
    /// nothing unless it is a command, and a command said over a long sentence must not be lost.
    static let loneSpread: TimeInterval = 1
    /// A pace outside these is no voice's: something stopped the sound midway (a call).
    static let paces = 0.03...0.15

    var isEmpty: Bool { utterances.isEmpty }
    /// What was playing last, for the log.
    var lastText: String { utterances.last?.text ?? "" }

    mutating func started(_ id: Int, text: String, at: TimeInterval) {
        utterances.removeAll { ($0.end ?? at) < at - Self.kept }
        var said = 0.0
        var words: [(String, Double, Bool)] = []
        let names = SpokenValues.names(in: text)
        for token in text.split(whereSeparator: \.isWhitespace) {
            for word in VoiceTurn.normalized(String(token)).split(separator: " ").map(String.init) {
                words.append((word, said, names[words.count] || Self.isYoursAlways(word)))
            }
            said += Double(token.count + 1)
        }
        utterances.append(Utterance(id: id, text: text, words: words, length: max(said, 1), start: at))
    }

    mutating func finished(_ id: Int, at: TimeInterval) {
        guard let index = utterances.firstIndex(where: { $0.id == id && $0.end == nil }) else { return }
        utterances[index].end = at
        let whole = utterances[index]
        let taken = (at - whole.start - whole.held) / whole.length
        if whole.length >= 20, Self.paces.contains(taken) { pace = taken }
    }

    /// The speech is held in place, or goes on from there: what is left of it is played that much later.
    mutating func hold(_ on: Bool, at: TimeInterval) {
        if on { heldAt = heldAt ?? at; return }
        guard let since = heldAt else { return }
        heldAt = nil
        for index in utterances.indices where utterances[index].end == nil {
            utterances[index].pauses.append(since...max(since, at))
        }
    }

    /// The speech was cut: what was playing stopped there.
    mutating func cut(at: TimeInterval) {
        let at = heldAt ?? at
        heldAt = nil
        for index in utterances.indices where utterances[index].end == nil {
            // Its words up to here were played at the pace, not squeezed into the time it had.
            let pace = pace ?? Self.usualPace
            let spoken = at - utterances[index].start - utterances[index].held
            let reached = spoken / pace * Self.unknownSpread
            utterances[index].words.removeAll { $0.at > reached }
            utterances[index].length = max(1, spoken / pace)
            utterances[index].end = at
        }
    }

    /// When it was playing, up to `now`, with the time a leak takes to be heard: sound then may be its own.
    /// Nothing was while it was held: what you said then is yours alone.
    func played(until now: TimeInterval) -> [ClosedRange<TimeInterval>] {
        utterances.flatMap { utterance in
            var pauses = utterance.pauses
            if let heldAt, utterance.end == nil { pauses.append(heldAt...max(heldAt, now)) }
            var from = utterance.start, ranges: [ClosedRange<TimeInterval>] = []
            for pause in pauses {
                ranges.append(from...max(from, min(now, pause.upperBound, pause.lowerBound + Self.latest)))
                from = pause.upperBound
            }
            if from < now || ranges.isEmpty {
                ranges.append(from...max(from, min(now, (utterance.end ?? now) + Self.latest)))
            }
            return ranges
        }
    }

    /// How a transcriber's result compares with what was playing while it was said.
    /// The last word of a volatile result may be the start of a played word, except for "no" and commands.
    func match(_ event: TranscriptEvent, text: String) -> Match {
        let heard = VoiceTurn.normalized(text).split(separator: " ").map(String.init)
        var match = Match(words: heard.count)
        guard !heard.isEmpty, !utterances.isEmpty else {
            match.others = heard
            match.strangers = heard
            match.longestOther = heard.count
            match.otherIndices = Array(heard.indices)
            return match
        }
        // A volatile result's range may begin with a silence: its words take half a second each at most, and come up
        // to a second late.
        let until = event.audio?.upperBound ?? event.at
        let from = max(event.audio?.lowerBound ?? -.infinity, until - Double(heard.count) * 0.5 - 1)
        let played = utterances.flatMap { played($0) }
        // Word times, one per word, when the final result says them.
        let times: [ClosedRange<TimeInterval>]? = {
            let each = event.words.flatMap { word in
                VoiceTurn.normalized(word.text).split(separator: " ").map { _ in word.said }
            }
            return each.count == heard.count ? each : nil
        }()
        func moment(_ word: Int) -> ClosedRange<TimeInterval> { times?[word] ?? min(from, until)...until }
        func canBe(_ word: Int, _ spoken: Played) -> Bool {
            let text = heard[word]
            let matches = text == spoken.text || (!event.isFinal && word == heard.count - 1 && spoken.text.hasPrefix(text)
                && text != "no" && !VoiceTurn.isStopWord(text) && VoiceTurn.addsToReply(text) != true)
            return matches && (heard.count > 1 || spoken.spread <= Self.loneSpread) && spoken.isHeard(in: moment(word))
        }
        // The longest run of heard words found in the played ones in the same order.
        var best = [[(count: Int, lags: [TimeInterval])]](
            repeating: Array(repeating: (0, []), count: played.count + 1), count: heard.count + 1)
        for i in heard.indices {
            for j in played.indices {
                if canBe(i, played[j]) {
                    let lag = times.map { [played[j].lag(at: $0[i].lowerBound)] } ?? []
                    best[i + 1][j + 1] = (best[i][j].count + 1, best[i][j].lags + lag)
                } else {
                    best[i + 1][j + 1] = best[i][j + 1].count >= best[i + 1][j].count ? best[i][j + 1] : best[i + 1][j]
                }
            }
        }
        let found = best[heard.count][played.count]
        match.matched = found.count
        // Follow the same choices as the table to find which heard words were left out.
        var i = heard.count, j = played.count
        var pairs: [Int: Int] = [:]
        while i > 0 {
            if j > 0, canBe(i - 1, played[j - 1]) {
                i -= 1
                j -= 1
                pairs[i] = j
            } else if j == 0 || best[i - 1][j].count >= best[i][j - 1].count {
                i -= 1
                match.others.append(Self.whole(heard, i))
                match.otherIndices.append(i)
            } else {
                j -= 1
            }
        }
        match.others.reverse()
        match.otherIndices.reverse()
        let names = SpokenValues.names(in: text)
        let isYours = heard.indices.map { names[$0] || Self.isYoursAlways(heard[$0]) }
        (match.garbled, match.hasYours) = Self.misheard(heard, isYours: isYours, as: played, pairs: pairs) {
            played[$1].isHeard(in: moment($0))
        }
        var run = 0, last = -2
        for index in match.otherIndices where !match.garbled.contains(index) {
            run = index == last + 1 ? run + 1 : 1
            last = index
            match.longestOther = max(match.longestOther, run)
            let word = heard[index], said = moment(index)
            let then = played.filter { $0.isHeard(in: said) }
            if then.contains(where: { $0.text == word }) { match.doubtful.insert(word) }
            if isYours[index] || !then.contains(where: {
                $0.text.count > word.count && ($0.text.hasPrefix(word) || $0.text.hasSuffix(word))
            }) { match.strangers.append(Self.whole(heard, index)) }
        }
        // Every one of the first words found, up to the first that is not.
        while match.leading < heard.count, best[match.leading + 1][played.count].count == match.leading + 1 {
            match.leading += 1
        }
        match.leadsForSure = match.leading > 0 && played.indices.contains {
            canBe(0, played[$0]) && played[$0].spread <= Self.loneSpread
        }
        if heard.count > 1, best[heard.count - 1][played.count].count == found.count {
            let last = heard[heard.count - 1]
            match.endsInCommand = VoiceTurn.isStopWord(last) || VoiceTurn.addsToReply(last) == true
                || event.isFinal && VoiceTurn.interrupting.contains(last)
        }
        if !found.lags.isEmpty { match.lag = found.lags.sorted()[found.lags.count / 2] }
        return match
    }

    /// The words heard that are its own, misheard: words of its own were due there, its own were heard right on both sides,
    /// and more than half of the letters are the same ("la visione con" while it says "la riunione con"). With nothing of
    /// its own after them they are yours: a correction comes last. So is a word that changes what was said, in either's words
    /// ("martedì" over "mercoledì"), a command, and one with nothing of its own left out there.
    /// Three or more together are not one leak misheard. `yours`: one of those not misheard is surely no leak (`Match.hasYours`).
    private static func misheard(_ heard: [String], isYours: [Bool], as played: [Played], pairs: [Int: Int],
                                 inTime: (_ word: Int, _ played: Int) -> Bool) -> (garbled: Set<Int>, yours: Bool) {
        var garbled: Set<Int> = [], yours = false, first = 0
        while first < heard.count {
            guard pairs[first] == nil else { first += 1; continue }
            var end = first + 1                                    // heard[first..<end]: none of them matched
            while end < heard.count, pairs[end] == nil { end += 1 }
            defer { first = end }
            guard let before = pairs[first - 1], let after = pairs[end], end - first <= 2, !isYours[first..<end].contains(true),
                  !played[before + 1..<after].contains(where: \.isValue) else { yours = true; continue }
            let due = before + 1..<after, letters = Self.letters(heard[first..<end])
            func isAlike(_ words: Range<Int>) -> Bool {
                inTime(first, words.lowerBound) && inTime(end - 1, words.upperBound - 1)
                    && (first..<end).allSatisfy { word in words.contains { inTime(word, $0) } }
                    && areAlike(letters, Self.letters(played[words].map(\.text)))
            }
            // Next to the word heard right before them, or to the one after: some between may not have been heard at all.
            let near = due.prefix(2 * letters.count), far = due.suffix(2 * letters.count)      // more words are never alike
            if near.contains(where: { isAlike(due.lowerBound..<$0 + 1) }) || far.contains(where: { isAlike($0..<due.upperBound) }) {
                garbled.formUnion(first..<end)
            }
        }
        return (garbled, yours)
    }

    private static func isYoursAlways(_ word: String) -> Bool {
        VoiceTurn.interrupting.contains(word) || VoiceTurn.isStopWord(word) || VoiceTurn.addWords.contains(word)
            || SpokenValues.isValue(word)
    }

    /// The "t" of "can't" alone would pass for a noise, and is what changes the sentence.
    private static func whole(_ heard: [String], _ index: Int) -> String {
        heard[index] == "t" && index > 0 ? heard[index - 1] + "t" : heard[index]
    }

    private static func letters(_ words: some Sequence<String>) -> [Character] {
        Array(words.joined().folding(options: .diacriticInsensitive, locale: nil))
    }

    /// More than half of the letters are the same, in order: fewer than half to change, add or leave out.
    private static func areAlike(_ a: [Character], _ b: [Character]) -> Bool {
        guard !a.isEmpty, !b.isEmpty else { return false }
        var row = Array(0...b.count)
        for i in a.indices {
            var diagonal = row[0]
            row[0] = i + 1
            for j in b.indices {
                let changed = diagonal + (a[i] == b[j] ? 0 : 1)
                diagonal = row[j + 1]
                row[j + 1] = min(changed, row[j] + 1, diagonal + 1)
            }
        }
        return 2 * row[b.count] < max(a.count, b.count)
    }

    /// When each word of an utterance may have been played: exact in proportion for one heard whole, else at the pace.
    private func played(_ utterance: Utterance) -> [Played] {
        utterance.words.compactMap { word in
            if let end = utterance.end {
                let at = (end - utterance.start - utterance.held) * min(1, word.at / utterance.length)
                return Played(text: word.text, times: utterance.times(from: at, to: at), spread: 0, isValue: word.isValue)
            }
            let spread = pace == nil ? Self.unknownSpread : Self.knownSpread
            let after = word.at * (pace ?? Self.usualPace)
            var times = utterance.times(from: after / spread, to: after * spread)
            if let heldAt {                                        // held: nothing after that was played
                times = times.filter { $0.lowerBound <= heldAt }.map { $0.lowerBound...min($0.upperBound, heldAt) }
            }
            return times.isEmpty ? nil : Played(text: word.text, times: times, spread: after * spread - after / spread,
                                                  isValue: word.isValue)
        }
    }
}

/// One thing the microphone heard while the instance spoke, or just after: kept on the server (§6.6), to tell from a real
/// iPhone what is its own voice and what is yours.
public struct VoiceSoundRow: Sendable, Equatable, Encodable {
    public enum Kind: String, Sendable, Encodable { case barge, echo, stop, add, resume }

    public var kind: Kind
    public var state: String
    public var heard: String
    public var playing: String
    public var words: Int
    public var matched: Int
    public var lag_s: Double?
    /// `resume`: how long the speech was held before it went on, and how sure the transcriber was of what it had heard.
    public var held_s: Double?
    public var confidence: Double?
    /// `HeardSound`: what the sound was, when it was no speech, how surely, and whether that settled it or the words did.
    public var sound: String?
    public var sound_sure: Double?
    public var decided: String?
    /// Filled in by the session: the audio route, the microphone's level and the playback volume then.
    public var route: String?
    public var level_db: Double?
    public var volume: Double?
    public var at_s: Double
}
