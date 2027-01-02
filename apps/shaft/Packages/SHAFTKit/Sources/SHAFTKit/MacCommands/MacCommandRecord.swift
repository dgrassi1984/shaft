#if os(macOS)
import Foundation
import Security

struct MacCommandRecord: Codable, Equatable, Sendable {
    let device: String
    let origin: String
    let id: String
    var name: String
    let secret: Data
    var grants: [String: MacCommandMode]
    var pendingOff: String? = nil
    var pendingGrants = false

    func matches(_ client: APIClient) -> Bool {
        device == client.credential.device && origin == LocalFiles.serverOrigin(client.credential.baseURL)
    }

    static func randomBytes() throws -> Data {
        var data = Data(count: 32)
        let status = data.withUnsafeMutableBytes { (bytes: UnsafeMutableRawBufferPointer) in
            SecRandomCopyBytes(kSecRandomDefault, bytes.count, bytes.baseAddress!)
        }
        guard status == errSecSuccess else {
            throw KeychainError(status: status, what: "generating random bytes")
        }
        return data
    }
}

@MainActor
protocol MacCommandRecordStore {
    func load() throws -> MacCommandRecord?
    func save(_ record: MacCommandRecord) throws
    func delete() throws
}

struct KeychainMacCommandStore: MacCommandRecordStore {
    private var query: [String: Any] {
        get throws {
            [
                kSecClass as String: kSecClassGenericPassword,
                kSecAttrService as String: "io.github.dgrassi1984.shaft.mac-commands",
                kSecAttrAccount as String: "receiver",
                kSecAttrAccessGroup as String: try KeychainStore.forMainBundle().accessGroup,
                kSecUseDataProtectionKeychain as String: true,
            ]
        }
    }

    func load() throws -> MacCommandRecord? {
        var query = try query
        query[kSecReturnData as String] = true
        query[kSecMatchLimit as String] = kSecMatchLimitOne
        var item: CFTypeRef?
        let status = SecItemCopyMatching(query as CFDictionary, &item)
        if status == errSecItemNotFound { return nil }
        guard status == errSecSuccess, let data = item as? Data else {
            throw KeychainError(status: status, what: "reading Mac commands")
        }
        return try JSONDecoder().decode(MacCommandRecord.self, from: data)
    }

    func save(_ record: MacCommandRecord) throws {
        let query = try query
        let attributes: [String: Any] = [
            kSecValueData as String: try JSONEncoder().encode(record),
            kSecAttrAccessible as String: kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly,
        ]
        var status = SecItemUpdate(query as CFDictionary, attributes as CFDictionary)
        if status == errSecItemNotFound {
            status = SecItemAdd(query.merging(attributes) { $1 } as CFDictionary, nil)
        }
        guard status == errSecSuccess else {
            throw KeychainError(status: status, what: "keeping Mac commands")
        }
    }

    func delete() throws {
        let status = SecItemDelete(try query as CFDictionary)
        guard status == errSecSuccess || status == errSecItemNotFound else {
            throw KeychainError(status: status, what: "removing Mac commands")
        }
    }
}

/// A dev run's record, in its own folder: never the operator's Keychain.
struct FileMacCommandStore: MacCommandRecordStore {
    let url: URL

    func load() throws -> MacCommandRecord? {
        guard FileManager.default.fileExists(atPath: url.path) else { return nil }
        return try JSONDecoder().decode(MacCommandRecord.self, from: Data(contentsOf: url))
    }

    func save(_ record: MacCommandRecord) throws {
        try JSONEncoder().encode(record).write(to: url, options: .atomic)
        try FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: url.path)
    }

    func delete() throws {
        if FileManager.default.fileExists(atPath: url.path) { try FileManager.default.removeItem(at: url) }
    }
}

final class MemoryMacCommandStore: MacCommandRecordStore {
    private var record: MacCommandRecord?

    init(_ record: MacCommandRecord? = nil) { self.record = record }

    func load() throws -> MacCommandRecord? { record }
    func save(_ record: MacCommandRecord) throws { self.record = record }
    func delete() throws { record = nil }
}
#endif
