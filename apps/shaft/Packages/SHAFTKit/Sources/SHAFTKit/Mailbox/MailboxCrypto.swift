import CryptoKit
import Foundation

public struct MailboxKey: Codable, Equatable, Sendable {
    public let id: String
    public let bytes: Data

    public init(id: String, bytes: Data) throws {
        guard id.utf8.count == 8,
              id.utf8.allSatisfy({ (48...57).contains($0) || (97...102).contains($0) }),
              bytes.count == 32 else { throw MailboxCrypto.Failure.invalidKey }
        self.id = id
        self.bytes = bytes
    }

    private enum CodingKeys: String, CodingKey {
        case id
        case bytes = "key"
    }

    public init(from decoder: Decoder) throws {
        let fields = try decoder.container(keyedBy: CodingKeys.self)
        try self.init(id: fields.decode(String.self, forKey: .id), bytes: fields.decode(Data.self, forKey: .bytes))
    }
}

public enum MailboxCrypto {
    public enum Failure: Error, Equatable {
        case invalidKey
        case keyChanged
        case damagedItem
    }

    public static func seal(_ item: MailboxItem, with key: MailboxKey, id: UUID = UUID(),
                            created: Date = Date()) throws -> MailboxEnvelope {
        // Whole milliseconds: the date is authenticated, and has to come back from CloudKit as it went.
        let created = Date(timeIntervalSince1970: (created.timeIntervalSince1970 * 1000).rounded() / 1000)
        let plaintext = try PropertyListSerialization.data(fromPropertyList: item.dictionary,
                                                          format: .binary, options: 0)
        let box = try AES.GCM.seal(plaintext, using: SymmetricKey(data: key.bytes),
                                  authenticating: header(kind: item.kind, id: id, keyID: key.id, created: created))
        guard let combined = box.combined else { throw Failure.damagedItem }
        return MailboxEnvelope(kind: item.kind, id: id, keyID: key.id, created: created, sealed: combined)
    }

    public static func open(_ envelope: MailboxEnvelope, with key: MailboxKey) throws -> MailboxItem {
        guard envelope.keyID == key.id else { throw Failure.keyChanged }
        do {
            let box = try AES.GCM.SealedBox(combined: envelope.sealed)
            let plaintext = try AES.GCM.open(
                box, using: SymmetricKey(data: key.bytes),
                authenticating: header(kind: envelope.kind, id: envelope.id, keyID: envelope.keyID,
                                       created: envelope.created))
            var format = PropertyListSerialization.PropertyListFormat.binary
            let payload = try PropertyListSerialization.propertyList(from: plaintext, format: &format)
            guard format == .binary, let dictionary = payload as? [String: Any],
                  let item = MailboxItem(kind: envelope.kind, dictionary: dictionary)
            else { throw Failure.damagedItem }
            return item
        } catch {
            throw Failure.damagedItem
        }
    }

    private static func header(kind: MailboxItem.Kind, id: UUID, keyID: String, created: Date) -> Data {
        // Version 1 uses a fixed field order. None of the field alphabets contains a colon.
        Data(("shaft-mailbox:1:\(keyID):\(kind.rawValue):\(id.uuidString.lowercased())"
            + ":\(Int64((created.timeIntervalSince1970 * 1000).rounded()))").utf8)
    }
}
