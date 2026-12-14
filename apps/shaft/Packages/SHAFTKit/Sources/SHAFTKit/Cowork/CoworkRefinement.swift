import Foundation

/// Chooses a Co-work request's final text from an optional Whisper refinement and Apple's on-device fallback.
public enum CoworkRefinement {
    public enum Kind: Sendable, Equatable {
        /// Hold-to-talk: no instance name is required; Whisper's trimmed text is used directly when non-empty.
        case direct
        /// Name-addressed or follow-up segment: Whisper's text must still pass `CoworkAddressing` (stripping the
        /// instance's name); if it does not, fall back to Apple's already-addressed text.
        case addressed(at: TimeInterval, deliveredAt: TimeInterval?)
        #if os(macOS)
        /// Manual mode voice command (`"<name>, go"` / `"<name>, vai"`): strip the trailing send command from
        /// Whisper's text when present, otherwise fall back to Apple's stripped remainder.
        case manualCommand(instance: String)
        #endif
    }

    /// Return Whisper's refined text (with addressing or send command stripped per `kind`) when valid, otherwise
    /// `fallback`. Returns nil when neither yields a request containing a letter or number.
    public static func resolve(
        whisper: String?,
        fallback: String?,
        kind: Kind,
        addressing: CoworkAddressing
    ) -> String? {
        if let rawWhisper = whisper?.trimmingCharacters(in: .whitespacesAndNewlines),
           hasWord(rawWhisper) {
            switch kind {
            case .direct:
                return rawWhisper
            case .addressed(let began, let deliveredAt):
                if let candidate = addressing.request(in: rawWhisper, at: began, deliveredAt: deliveredAt)?
                    .trimmingCharacters(in: .whitespacesAndNewlines),
                   hasWord(candidate) {
                    return candidate
                }
            #if os(macOS)
            case .manualCommand(let instance):
                if let (command, remaining) = CoworkCapture.command(in: rawWhisper, addressedTo: instance),
                   command == .send {
                    let trimmed = remaining.trimmingCharacters(in: .whitespacesAndNewlines)
                    if hasWord(trimmed) {
                        return trimmed
                    }
                }
            #endif
            }
        }
        guard let fallback = fallback?.trimmingCharacters(in: .whitespacesAndNewlines),
              hasWord(fallback) else { return nil }
        return fallback
    }

    /// Join an optional earlier manual-draft prefix with the resolved tail segment.
    public static func combine(prefix: String?, segment: String?) -> String? {
        let head = prefix?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        let tail = segment?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        switch (hasWord(head), hasWord(tail)) {
        case (true, true): return head + " " + tail
        case (true, false): return head
        case (false, true): return tail
        case (false, false): return nil
        }
    }

    private static func hasWord(_ text: String) -> Bool {
        text.contains { $0.isLetter || $0.isNumber }
    }
}
