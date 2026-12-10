import Foundation
import Security

enum WatchMailboxKeychain {
    private static let service = "SHAFT Watch Mailbox"

    private static var query: [String: Any] {
        [kSecClass as String: kSecClassGenericPassword, kSecAttrService as String: service,
         kSecAttrAccount as String: "key", kSecAttrSynchronizable as String: false]
    }

    static func read() -> MailboxKey? {
        var request = query
        request[kSecReturnData as String] = true
        request[kSecMatchLimit as String] = kSecMatchLimitOne
        var result: CFTypeRef?
        guard SecItemCopyMatching(request as CFDictionary, &result) == errSecSuccess,
              let data = result as? Data else { return nil }
        return try? JSONDecoder().decode(MailboxKey.self, from: data)
    }

    static func write(_ key: MailboxKey?) throws {
        if let key {
            let data = try JSONEncoder().encode(key)
            let fields: [String: Any] = [kSecValueData as String: data,
                                         kSecAttrAccessible as String: kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly]
            let result = SecItemUpdate(query as CFDictionary, fields as CFDictionary)
            if result == errSecItemNotFound {
                try check(SecItemAdd(query.merging(fields) { _, value in value } as CFDictionary, nil))
            } else {
                try check(result)
            }
        } else {
            let result = SecItemDelete(query as CFDictionary)
            if result != errSecItemNotFound { try check(result) }
        }
    }

    private static func check(_ result: OSStatus) throws {
        guard result == errSecSuccess else {
            throw MailboxUnavailable("SHAFT could not update the Watch mailbox key in Keychain.")
        }
    }
}
