import Foundation

/// Shared by windows. Only the fact of an edit crosses the composer boundary.
@MainActor
public final class TypedPreparation {
    public enum Event {
        case focus, firstCharacter, edit
    }

    static let shared = TypedPreparation()
    private struct Conversation: Hashable {
        let server: URL
        let instance: String
        let ref: ChatRef
    }
    private var last: [Conversation: TimeInterval] = [:]
    private var unsupported: Set<URL> = []
    private let now: () -> TimeInterval

    init(now: @escaping () -> TimeInterval = { ProcessInfo.processInfo.systemUptime }) {
        self.now = now
    }

    func shouldAsk(_ event: Event, server: URL, instance: String, ref: ChatRef,
                   writable: Bool, replying: Bool, speaking: Bool) -> Bool {
        guard writable, !ref.isEarlier, !replying, !speaking,
              server != DemoServer.baseURL, !unsupported.contains(server) else { return false }
        let key = Conversation(server: server, instance: instance, ref: ref)
        let time = now()
        if let previous = last[key] {
            guard time - previous >= 60 else { return false }
        } else if case .edit = event {
            return false
        }
        last[key] = time
        return true
    }

    func failed(_ error: APIError, server: URL) {
        if error.status == 404 { unsupported.insert(server) }
    }
}

extension APIClient {
    @MainActor
    func prepareTyped(_ instance: String, cid: String?) async {
        struct Body: Encodable { let cid: String? }
        struct Answer: Decodable { let warming: Bool }
        do {
            let _: Answer = try await post("/app/v1/chat/\(instance)/prepare", json: Body(cid: cid))
        } catch let error as APIError {
            TypedPreparation.shared.failed(error, server: credential.baseURL)
        } catch {}
    }
}
