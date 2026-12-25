import Foundation

extension APIClient {
    public func sshHosts(_ instance: String) async throws -> SSHHosts {
        try await sshRequest("GET", [instance])
    }

    public func scanSSHHost(_ instance: String, host: String, port: Int) async throws -> SSHScan {
        struct Body: Encodable {
            let host: String
            let port: Int
        }
        return try await postSSH([instance, "scan"], body: Body(host: host, port: port))
    }

    public func addSSHHost(_ instance: String, label: String, host: String, port: Int,
                           user: String, hostKey: String) async throws -> SSHHosts {
        struct Body: Encodable {
            let label: String
            let host: String
            let port: Int
            let user: String
            let hostKey: String
        }
        return try await postSSH([instance], body: Body(label: label, host: host, port: port,
                                                       user: user, hostKey: hostKey))
    }

    public func testSSHHost(_ instance: String, id: String) async throws -> SSHHosts {
        try await postSSH([instance, id, "test"], body: [String: String]())
    }

    public func setSSHHostMode(_ instance: String, id: String, mode: SSHHost.Mode) async throws -> SSHHosts {
        guard mode != .unknown else {
            throw APIError.decoding(path: "/app/v1/ssh", message: "Invalid SSH command mode.")
        }
        return try await postSSH([instance, id, "mode"], body: ["mode": mode.rawValue])
    }

    public func trustSSHHost(_ instance: String, id: String, hostKey: String) async throws -> SSHHosts {
        struct Body: Encodable {
            let hostKey: String
        }
        return try await postSSH([instance, id, "trust"], body: Body(hostKey: hostKey))
    }

    public func removeSSHHost(_ instance: String, id: String) async throws -> SSHHosts {
        try await postSSH([instance, id, "remove"], body: [String: String]())
    }

    public func sshHostLog(_ instance: String, id: String) async throws -> [SSHRun] {
        let answer: SSHRunLog = try await sshRequest("GET", [instance, id, "log"])
        return answer.runs
    }

    private func postSSH<T: Decodable>(_ components: [String], body: some Encodable) async throws -> T {
        try await sshRequest("POST", components, body: Self.encode(body, path: "/app/v1/ssh"))
    }

    private func sshRequest<T: Decodable>(_ method: String, _ components: [String],
                                           body: Data? = nil) async throws -> T {
        var request = makeRequest(method, "/app/v1/ssh")
        let url = components.reduce(request.url!) { $0.appending(component: $1) }
        request.url = url
        let path = url.path(percentEncoded: true)
        if let body {
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
            request.httpBody = body
        }
        let (data, _) = try await send(request, path: path)
        return try Self.decode(data, path: path)
    }
}
