import Foundation

extension APIClient {
    public func coworkThread(instance: String) async throws -> (id: String, title: String) {
        struct Response: Decodable {
            struct Chat: Decodable {
                let id: String
                let title: String
            }

            let chat: Chat
        }

        let response: Response = try await post("/app/v1/chat/\(instance)/cowork", json: [String: String]())
        return (response.chat.id, response.chat.title)
    }
}

#if os(macOS)
extension Feed {
    /// Match by the server's watch IDs, falling back to turn order for feeds without them.
    public func coworkReply(to mid: String) -> AssistantItem? {
        let items = content?.items ?? []
        let replies = items.compactMap { item -> AssistantItem? in
            if case .assistant(let reply) = item { return reply }
            return nil
        }
        if let reply = replies.first(where: { $0.watchMids?.contains(mid) == true }) { return reply }
        guard let turn = coworkUserTurn(to: mid), !turn.interjected || turn.after != nil else { return nil }
        let reply = replies.first { $0.k > (turn.after ?? turn.k) }
        return reply?.watchMids == nil ? reply : nil
    }

    public func coworkIsWorking(on mid: String) -> Bool {
        guard let reply else { return false }
        if let mids = reply.watchMids { return mids.contains(mid) }
        guard let turn = coworkUserTurn(to: mid) else { return false }
        return coworkReply(to: mid) == nil && (content?.queued.contains { $0.mid == mid } == false)
            && turn.ts <= reply.started
    }

    private func coworkUserTurn(to mid: String) -> UserItem? {
        for case .user(let user) in content?.items ?? [] {
            if user.mid == mid || user.watchMids?.contains(mid) == true { return user }
        }
        return nil
    }
}
#endif
