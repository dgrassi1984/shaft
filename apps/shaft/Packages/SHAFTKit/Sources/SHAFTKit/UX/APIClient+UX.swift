import Foundation

extension APIClient {
    func uxDefault() async throws -> Bool {
        struct Answer: Decodable { let `default`: Bool }
        let answer: Answer = try await get("/app/v1/ux")
        return answer.default
    }

    func sendUX(batch: String, jsonLines: Data, version: String, build: String) async throws {
        struct App: Encodable {
            let platform = Platform.current
            let version: String
            let build: String
        }
        let path = "/app/v1/ux"
        var request = makeRequest("POST", path)
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        var data = Data("{\"batch\":".utf8)
        data.append(try Self.encode(batch, path: path))
        data.append(Data(",\"app\":".utf8))
        data.append(try Self.encode(App(version: version, build: build), path: path))
        data.append(Data(",\"events\":[".utf8))
        // A crash can cut the last line short: it is left out, or the server would refuse the whole batch.
        let lines = jsonLines.split(separator: 10).filter { (try? JSONSerialization.jsonObject(with: $0)) != nil }
        for (index, line) in lines.enumerated() {
            if index != 0 { data.append(44) }
            data.append(line)
        }
        data.append(Data("]}".utf8))
        request.httpBody = data
        let (_, http) = try await send(request, path: path)
        guard http.statusCode == 200 else { throw APIError.http(status: http.statusCode, body: "") }
    }
}
