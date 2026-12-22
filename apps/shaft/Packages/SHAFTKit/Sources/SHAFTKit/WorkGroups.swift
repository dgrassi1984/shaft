import Foundation

public struct WorkGroupRef: Codable, Sendable, Hashable, Identifiable {
    public var id: String
    public var name: String

    public init(id: String, name: String) {
        self.id = id
        self.name = name
    }
}

public struct WorkGroupResponse: Codable, Sendable, Equatable {
    public var work: String
    public var group: WorkGroupRef?
    public var groupBy: String?
}

extension APIClient {
    public func setWorkGroup(_ instance: String, work: String, group: String?) async throws -> WorkGroupResponse {
        struct Body: Encodable {
            let work: String
            let groupId: String?

            enum CodingKeys: String, CodingKey { case work, groupId }
            func encode(to encoder: Encoder) throws {
                var fields = encoder.container(keyedBy: CodingKeys.self)
                try fields.encode(work, forKey: .work)
                try fields.encode(groupId, forKey: .groupId)
            }
        }
        let path = "/app/v1/work-group"
        var request = makeRequest("POST", path)
        request.url = request.url!.appending(component: instance)
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try Self.encode(Body(work: work, groupId: group), path: path)
        let (data, _) = try await send(request, path: path)
        return try Self.decode(data, path: path)
    }
}
