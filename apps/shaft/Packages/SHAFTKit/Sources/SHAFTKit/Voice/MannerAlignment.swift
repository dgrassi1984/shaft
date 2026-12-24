import Foundation

/// Which part of the sound each word is. The transcriber gives a word's times only some seconds after the turn has been
/// sent, so they are estimated here: the pauses in the sound are matched to gaps between words, then the words between
/// two pauses share that stretch by their length. Within a tenth of a second or so, which is enough to tell which word
/// stood out; nil when text and sound do not agree.
enum MannerAlignment {
    /// 10 ms of sound: when it was, how loud (dB), and whether it had a pitch.
    struct Frame {
        var at: TimeInterval
        var level: Float
        var voiced: Bool
    }

    /// Silence this long is between words, not a consonant inside one.
    static let pauseS: TimeInterval = 0.18
    /// Letters a second: slower or faster than anyone speaks, the text is not what was heard here.
    static let pace = 3.0...28.0

    static func align(_ pieces: [SaidTurn.Piece], frames: [Frame]) -> [TranscriptEvent.Word]? {
        let words = pieces.flatMap { piece in
            piece.text.split(whereSeparator: \.isWhitespace).filter { $0.contains { $0.isLetter || $0.isNumber } }
                .map { (text: String($0), weight: weight($0), breaks: $0.last?.isPunctuation == true, audio: piece.audio) }
        }
        let stretches = Self.stretches(frames)
        guard !words.isEmpty, !stretches.isEmpty, stretches.count <= words.count, words.count < 600 else { return nil }
        // Weight of the first n words, and seconds a unit of weight takes in the whole turn.
        let upTo = words.reduce(into: [0.0]) { $0.append($0.last! + $1.weight) }
        let spoken = stretches.reduce(0) { $0 + $1.upperBound - $1.lowerBound }
        guard spoken > 0.1, pace.contains(upTo.last! / spoken) else { return nil }
        let unit = spoken / upTo.last!

        // cost[n]: the best way to fit the first n words in the stretches so far.
        var cost = [Double](repeating: .infinity, count: words.count + 1)
        cost[0] = 0
        var starts: [[Int]] = []
        for (index, stretch) in stretches.enumerated() {
            var next = [Double](repeating: .infinity, count: words.count + 1)
            var from = [Int](repeating: 0, count: words.count + 1)
            let length = stretch.upperBound - stretch.lowerBound
            for start in 0..<words.count where cost[start].isFinite {
                for end in (start + 1)...words.count {
                    let expected = (upTo[end] - upTo[start]) * unit
                    if expected > 3 * length, end > start + 1 { break }
                    var price = cost[start] + pow(log(expected / length), 2) * min(length, expected) * 10
                    if index < stretches.count - 1, end < words.count, !words[end - 1].breaks { price += 1 }
                    if let audio = words[start].audio { price += 4 * max(0, audio.lowerBound - stretch.upperBound - 0.3) }
                    if let audio = words[end - 1].audio { price += 4 * max(0, stretch.lowerBound - audio.upperBound - 0.3) }
                    if price < next[end] {
                        next[end] = price
                        from[end] = start
                    }
                }
            }
            cost = next
            starts.append(from)
        }
        guard let total = cost.last, total.isFinite else { return nil }

        var result: [TranscriptEvent.Word] = []
        var end = words.count
        for index in stretches.indices.reversed() {
            let start = starts[index][end], stretch = stretches[index]
            let length = stretch.upperBound - stretch.lowerBound
            // A stretch far from what its words should take: the match is a guess, and so would be any word's place.
            let ratio = (upTo[end] - upTo[start]) * unit / length
            guard ratio > 0.4, ratio < 2.5 else { return nil }
            // The last word before a pause is drawn out.
            let drawn = words[end - 1].weight * 0.25, whole = upTo[end] - upTo[start] + drawn
            func edge(_ word: Int) -> TimeInterval {
                if word == start { return stretch.lowerBound }
                if word == end { return stretch.upperBound }
                return quietest(near: stretch.lowerBound + (upTo[word] - upTo[start]) / whole * length, in: frames)
            }
            for word in (start..<end).reversed() {
                let from = edge(word)
                result.append(.init(text: " " + words[word].text, said: from...max(from, edge(word + 1))))
            }
            end = start
        }
        return result.reversed()
    }

    /// The parts with speech, between pauses. A click or a breath alone is not one.
    static func stretches(_ frames: [Frame]) -> [ClosedRange<TimeInterval>] {
        let voiced = frames.filter(\.voiced).map(\.level).sorted()
        guard !voiced.isEmpty else { return [] }
        let floor = voiced[voiced.count * 9 / 10] - 28
        var found: [(range: ClosedRange<TimeInterval>, voiced: Int)] = []
        for frame in frames where frame.voiced || frame.level > floor {
            if let last = found.last, frame.at - last.range.upperBound < pauseS {
                found[found.count - 1] = (last.range.lowerBound...frame.at, last.voiced + (frame.voiced ? 1 : 0))
            } else {
                found.append((frame.at...frame.at, frame.voiced ? 1 : 0))
            }
        }
        return found.filter { $0.voiced >= 5 }.map(\.range)
    }

    /// Words tend to meet where it is quieter: the nearest dip, when there is one close by.
    private static func quietest(near at: TimeInterval, in frames: [Frame]) -> TimeInterval {
        frames.lazy.filter { abs($0.at - at) <= 0.04 }.min { $0.level < $1.level }?.at ?? at
    }

    /// How long a word takes, in letters: a number is read out, an h is not.
    private static func weight(_ word: Substring) -> Double {
        word.reduce(0.5) { sum, letter in
            if letter.isNumber { return sum + 4 }
            return letter.isLetter && letter.lowercased() != "h" ? sum + 1 : sum
        }
    }
}
