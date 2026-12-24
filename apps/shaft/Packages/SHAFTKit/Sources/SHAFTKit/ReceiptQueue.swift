import Foundation

public enum ReceiptTarget: Codable, Hashable, Sendable {
    case message(file: String)
    case chat(cid: String, k: Int)
}

public enum ReceiptState: String, Codable, Hashable, Sendable {
    case shown, read
}

public struct ReceiptEvent: Codable, Equatable, Sendable {
    public let instance: String
    public let target: ReceiptTarget
    public let state: ReceiptState
    public let at: Date
    public let source: Source?

    public enum Source: String, Codable, Hashable, Sendable {
        case watch
    }

    public init(instance: String, target: ReceiptTarget, state: ReceiptState, at: Date = Date(),
                source: Source? = nil) {
        self.instance = instance
        self.target = target
        self.state = state
        self.at = at
        self.source = source
    }

    fileprivate func matches(_ other: Self) -> Bool {
        instance == other.instance && target == other.target && state == other.state && source == other.source
    }
}

/// Unacknowledged receipts. The same small store is used on the watch, where the relay supplies the acknowledgement.
@MainActor
public final class ReceiptQueue {
    enum Disposition: Sendable {
        case remove, retry
    }

    public private(set) var events: [ReceiptEvent] = []
    private let file: URL
    private let limit: Int
    private var draining = false

    public init(file: URL, limit: Int = 500) {
        self.file = file
        self.limit = max(1, limit)
        if let data = try? Data(contentsOf: file),
           let saved = try? JSONDecoder().decode([ReceiptEvent].self, from: data) {
            events = Array(saved.suffix(self.limit))
        }
    }

    @discardableResult
    public func enqueue(_ event: ReceiptEvent) -> Bool {
        enqueue([event])
    }

    @discardableResult
    func enqueue(_ additions: [ReceiptEvent]) -> Bool {
        var changed = false
        for event in additions where !events.contains(where: { $0.matches(event) }) {
            if events.count == limit {
                // Keep deliberate reads ahead of screen observations.
                if let shown = events.firstIndex(where: { $0.state == .shown }) {
                    events.remove(at: shown)
                } else if event.state == .read {
                    events.removeFirst()
                } else {
                    continue
                }
            }
            events.append(event)
            changed = true
        }
        if changed { save() }
        return changed
    }

    public func acknowledge(_ event: ReceiptEvent) {
        guard let index = events.firstIndex(of: event) else { return }
        events.remove(at: index)
        save()
    }

    public func clear() {
        events.removeAll()
        save()
    }

    func flush(send: @MainActor (String, [ReceiptEvent]) async -> Disposition) async {
        guard !draining else { return }
        draining = true
        defer { draining = false }
        while !Task.isCancelled, let instance = events.first?.instance {
            let batch = Array(events.lazy.filter { $0.instance == instance }.prefix(100))
            let result = await send(instance, batch)
            guard !Task.isCancelled else { return }
            switch result {
            case .remove:
                events.removeAll { batch.contains($0) }
                save()
            case .retry:
                return
            }
        }
    }

    private func save() {
        if events.isEmpty {
            try? FileManager.default.removeItem(at: file)
        } else {
            try? FileManager.default.createDirectory(at: file.deletingLastPathComponent(), withIntermediateDirectories: true)
            if let data = try? JSONEncoder().encode(events) {
                try? data.write(to: file, options: .atomic)
            }
        }
    }
}
