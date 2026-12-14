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
