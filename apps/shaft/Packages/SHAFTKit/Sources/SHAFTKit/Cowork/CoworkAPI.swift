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
extension APIError {
    public var coworkThreadUnavailable: Bool {
        if status == 404 || status == 409 { return true }
        guard case .server(_, let error) = self, error.code == "refused" else { return false }
        let message = Self.spoken(error.message).lowercased()
        return message.hasPrefix("that thread has ended") || message.hasPrefix("not a chat of ")
    }
}

extension Feed {
    /// Watch IDs track which Watch messages a reply heard. Other IDs on a combined turn use turn order.
    public func coworkReply(to mid: String) -> AssistantItem? {
        let items = content?.items ?? []
        let replies = items.compactMap { item -> AssistantItem? in
            if case .assistant(let reply) = item { return reply }
            return nil
        }
        if let reply = replies.first(where: { $0.watchMids?.contains(mid) == true }) { return reply }
        guard let turn = coworkUserTurn(to: mid), !turn.interjected || turn.after != nil else { return nil }
        let reply = replies.first { $0.k > (turn.after ?? turn.k) }
        let combined = turn.mids?.contains(mid) == true && turn.watchMids?.contains(mid) != true
        return reply?.watchMids == nil || combined ? reply : nil
    }

    public func coworkIsWorking(on mid: String) -> Bool {
        guard let reply else { return false }
        if reply.watchMids?.contains(mid) == true { return true }
        guard let turn = coworkUserTurn(to: mid) else { return false }
        let combined = turn.mids?.contains(mid) == true && turn.watchMids?.contains(mid) != true
        guard reply.watchMids == nil || combined else { return false }
        return coworkReply(to: mid) == nil && (content?.queued.contains { $0.mid == mid } == false)
            && turn.ts <= reply.started
    }

    public func coworkStreamID(on mid: String) -> String? {
        coworkIsWorking(on: mid) ? reply?.streamId : nil
    }

    private func coworkUserTurn(to mid: String) -> UserItem? {
        for case .user(let user) in content?.items ?? [] {
            if user.mid == mid || user.watchMids?.contains(mid) == true || user.mids?.contains(mid) == true {
                return user
            }
        }
        return nil
    }
}
#endif
