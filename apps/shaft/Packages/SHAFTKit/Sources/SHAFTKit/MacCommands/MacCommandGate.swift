#if os(macOS)
import CryptoKit
import CoreFoundation
import Foundation

enum MacCommandGate {
    struct Run: Sendable {
        let id: String
        let instance: String
        let mode: MacCommandMode
        let command: String
        let input: String
        let timeout: Int

        func allowed(by grants: [String: MacCommandMode]) -> Bool {
            guard let local = grants[instance] else { return false }
            return mode == .ask || local == .free
        }
    }

    enum Refusal: Error, Equatable {
        case signature
        case nonce
        case invalid(id: String?)
        case notAllowed(id: String)
    }

    static func verify(_ envelope: MacCommandWork.Envelope, nonce: String,
                       record: MacCommandRecord) -> Result<Run, Refusal> {
        let bytes = Data(envelope.payload.utf8)
        guard record.secret.count == 32, let code = MacCommandHex.decode(envelope.mac, count: 32),
              HMAC<SHA256>.isValidAuthenticationCode(code, authenticating: bytes,
                                                     using: SymmetricKey(data: record.secret)) else {
            return .failure(.signature)
        }
        guard let fields = (try? JSONSerialization.jsonObject(with: bytes)) as? [String: Any] else {
            return .failure(.invalid(id: nil))
        }
        let id = (fields["id"] as? String).flatMap { MacCommandHex.decode($0, count: 16) == nil ? nil : $0 }
        let knownVersion = integer(fields["v"]) == 1
        guard fields["nonce"] as? String == nonce else { return .failure(.nonce) }
        guard knownVersion, fields["mac"] as? String == record.id, let id else {
            return .failure(.invalid(id: id))
        }

        guard fields["op"] as? String == "run",
              Set(fields.keys) == ["v", "nonce", "mac", "id", "op", "instance", "how", "command", "input", "timeout"] else {
            return .failure(.invalid(id: id))
        }
        guard let instance = fields["instance"] as? String, let local = record.grants[instance] else {
            return .failure(.notAllowed(id: id))
        }
        let mode: MacCommandMode
        switch fields["how"] as? String {
        case "approved": mode = .ask
        case "free" where local == .free: mode = .free
        case "free": return .failure(.notAllowed(id: id))
        default: return .failure(.invalid(id: id))
        }
        guard let command = fields["command"] as? String, (1...4000).contains(command.unicodeScalars.count),
              !command.utf8.contains(0), !command.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
              let input = fields["input"] as? String, input.unicodeScalars.count <= 100_000,
              let timeout = integer(fields["timeout"]), (1...90).contains(timeout) else {
            return .failure(.invalid(id: id))
        }
        return .success(Run(id: id, instance: instance, mode: mode, command: command, input: input, timeout: timeout))
    }

    private static func integer(_ value: Any?) -> Int? {
        guard let value = value as? NSNumber, CFGetTypeID(value) != CFBooleanGetTypeID(),
              !["d", "f"].contains(String(cString: value.objCType)) else { return nil }
        return Int(value.stringValue)
    }
}
#endif
