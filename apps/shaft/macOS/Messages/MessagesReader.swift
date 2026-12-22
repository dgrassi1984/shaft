import Foundation
import Security
import SQLite3

/// The privileged half of SHAFT's read-only Signal and WhatsApp access (supervisor/messengers.py is the other half).
///
/// macOS guards both stores: WhatsApp's archive needs Full Disk Access, and the key of Signal's encrypted database is a
/// Keychain item only Signal may read without asking. A grant belongs to a signed app, so the server on this Mac runs
/// this app's own executable with `--messages-reader`: no window, requests on standard input, answers on standard
/// output, until its input closes. It never writes to either store, and it decides nothing about instances: which
/// conversations one may read is the broker's check, on every call.
///
/// One process answers many requests: macOS's permission service keeps a file open for every process it has judged, and
/// a process for each question exhausts it, so that it then refuses everyone.
///
/// A request is one line of JSON, {"op": …}; its answer is one line, {"ok": true, "bytes": n} and then n bytes, or
/// {"ok": false, "error": a stable word, "message": …}. Operations: `status` (what is there and what is allowed; never
/// a prompt), `allow-signal` (asks for the Keychain item, with macOS's own prompt), `signal-key` (the item, without a
/// prompt), `whatsapp-query` ({sql, params, store: "contacts" for its address book} → rows) and `whatsapp-file`
/// ({path} → the file's bytes). The operations on Apple's Reminders, which do write, are `RemindersReader`'s.
enum MessagesReader {
    static let flag = "--messages-reader"
    /// Info.plist key the server looks for before it runs the app this way: an older SHAFT would open its window.
    static let protocolVersion = 1

    static let maxFile = 100_000_000
    static let maxRows = 1_000_000

    struct Failure: Error, Equatable {
        /// A stable word the server acts on; `message` is for people.
        let code: String
        let message: String
    }

    struct Places {
        var home = FileManager.default.homeDirectoryForCurrentUser
        var whatsApp: URL { home.appending(path: "Library/Group Containers/group.net.whatsapp.WhatsApp.shared") }
        var whatsAppStore: URL { whatsApp.appending(path: "ChatStorage.sqlite") }
        /// The address book WhatsApp keeps: the names behind the numbers (and the numberless identifiers) in groups.
        var whatsAppContacts: URL { whatsApp.appending(path: "ContactsV2.sqlite") }
        var whatsAppMedia: URL { whatsApp.appending(path: "Message") }
        var signalStore: URL { home.appending(path: "Library/Application Support/Signal/sql/db.sqlite") }
    }

    /// Answers requests until standard input closes and returns the exit status; nil when this is an ordinary launch.
    static func run(arguments: [String] = CommandLine.arguments) -> Int32? {
        guard arguments.contains(flag) else { return nil }
        signal(SIGPIPE, SIG_IGN)     // a server that went away is a failed write, not a crash report
        while let line = readLine(strippingNewline: true) {
            do {
                for part in reply(to: Data(line.utf8)) { try FileHandle.standardOutput.write(contentsOf: part) }
            } catch {
                return 1
            }
        }
        return 0
    }

    /// The answer to one request line: its header line, then the bytes it announces.
    static func reply(to line: Data, places: Places = Places()) -> [Data] {
        func header(_ value: [String: Any]) -> Data { json(value) + Data("\n".utf8) }
        do {
            let request = try object(line)
            let found = try autoreleasepool { try answer(request["op"] as? String ?? "", request, places: places) }
            return [header(["ok": true, "bytes": found.count]), found]
        } catch let failure as Failure {
            return [header(["ok": false, "error": failure.code, "message": failure.message])]
        } catch {
            return [header(["ok": false, "error": "failed", "message": error.localizedDescription])]
        }
    }

    static func answer(_ operation: String, _ request: [String: Any], places: Places = Places()) throws -> Data {
        if RemindersReader.handles(operation) { return json(try RemindersReader.answer(operation, request)) }
        if MapsReader.handles(operation) { return json(try MapsReader.answer(operation, request)) }
        switch operation {
        case "status": return json(state(places))
        case "allow-signal": return json(["key": try signalKey(asking: true)])
        case "signal-key": return json(["key": try signalKey(asking: false)])
        case "whatsapp-query":
            guard let sql = request["sql"] as? String else { throw Failure(code: "bad-request", message: "no sql") }
            let store = request["store"] as? String == "contacts" ? places.whatsAppContacts : places.whatsAppStore
            return json(["rows": try query(sql, request["params"] as? [Any] ?? [], store: store)])
        case "whatsapp-file":
            guard let path = request["path"] as? String else { throw Failure(code: "bad-request", message: "no path") }
            return try file(path, under: places.whatsAppMedia)
        default: throw Failure(code: "bad-request", message: "unknown operation \(operation)")
        }
    }

    // MARK: What is there, what is allowed

    static func state(_ places: Places) -> [String: Any] {
        ["whatsapp": whatsAppState(places), "signal": signalState(places)]
    }

    /// `ready`, `absent` (no archive: WhatsApp for Mac was never linked here) or `needs-disk-access`.
    static func whatsAppState(_ places: Places) -> String {
        do {
            try FileHandle(forReadingFrom: places.whatsAppStore).close()
            return "ready"
        } catch {
            return denied(error) ? "needs-disk-access" : "absent"
        }
    }

    /// `ready`, `absent` (no database or no key: Signal Desktop was never linked here) or `needs-keychain`.
    static func signalState(_ places: Places) -> String {
        guard FileManager.default.fileExists(atPath: places.signalStore.path) else { return "absent" }
        do {
            _ = try signalKey(asking: false)
            return "ready"
        } catch let failure as Failure {
            return failure.code
        } catch {
            return "needs-keychain"
        }
    }

    /// macOS answers EPERM to a process without the permission; a missing file is ENOENT.
    static func denied(_ error: any Error) -> Bool {
        var next: NSError? = error as NSError
        while let now = next {
            if now.domain == NSPOSIXErrorDomain, now.code == Int(EPERM) || now.code == Int(EACCES) { return true }
            if now.domain == NSCocoaErrorDomain, now.code == NSFileReadNoPermissionError { return true }
            next = now.userInfo[NSUnderlyingErrorKey] as? NSError
        }
        return false
    }

    // MARK: Signal's Keychain item

    /// The secret Signal Desktop keeps in the login keychain ("Signal Safe Storage"), which unwraps its database key.
    /// Without `asking`, an item this app may not read yet is `needs-keychain`, never a prompt over someone's work.
    static func signalKey(asking: Bool) throws -> String {
        SecKeychainSetUserInteractionAllowed(asking)
        defer { SecKeychainSetUserInteractionAllowed(true) }
        let query: [CFString: Any] = [kSecClass: kSecClassGenericPassword, kSecAttrService: "Signal Safe Storage",
                                      kSecReturnData: true, kSecMatchLimit: kSecMatchLimitOne]
        var found: CFTypeRef?
        let status = SecItemCopyMatching(query as CFDictionary, &found)
        switch status {
        case errSecSuccess:
            guard let data = found as? Data, let text = String(data: data, encoding: .utf8), !text.isEmpty else {
                throw Failure(code: "failed", message: "Signal's Keychain item is empty")
            }
            return text
        case errSecItemNotFound: throw Failure(code: "absent", message: "Signal has no key in this Mac's Keychain")
        case errSecInteractionNotAllowed, errSecAuthFailed, errSecUserCanceled:
            throw Failure(code: "needs-keychain", message: "SHAFT is not allowed to use Signal's Keychain item")
        default:
            let why = SecCopyErrorMessageString(status, nil) as String? ?? "error \(status)"
            throw Failure(code: "needs-keychain", message: "Signal's Keychain item could not be read: \(why)")
        }
    }

    // MARK: WhatsApp's archive

    /// One read-only statement on the archive. The authorizer refuses everything but reading, so a statement can
    /// neither change the archive nor attach another file.
    static func query(_ sql: String, _ params: [Any], store: URL) throws -> [[Any]] {
        do {
            try FileHandle(forReadingFrom: store).close()
        } catch {
            throw denied(error)
                ? Failure(code: "needs-disk-access", message: "SHAFT has no Full Disk Access")
                : Failure(code: "absent", message: "WhatsApp has no archive on this Mac")
        }
        // While WhatsApp has the archive open its write-ahead log is there, and the archive is read through it, with
        // SQLite's locks. Once WhatsApp has closed it there is none, and SQLite would have to create files beside the
        // archive: `immutable` reads it as it is instead.
        let live = FileManager.default.fileExists(atPath: store.path + "-wal")
        var uri = URLComponents()
        uri.scheme = "file"
        uri.path = store.path
        uri.queryItems = [URLQueryItem(name: "mode", value: "ro")]
            + (live ? [] : [URLQueryItem(name: "immutable", value: "1")])
        var db: OpaquePointer?
        defer { sqlite3_close_v2(db) }
        guard sqlite3_open_v2(uri.string ?? "", &db, SQLITE_OPEN_READONLY | SQLITE_OPEN_URI, nil) == SQLITE_OK else {
            throw broken(db)
        }
        sqlite3_busy_timeout(db, 5_000)
        sqlite3_set_authorizer(db, { _, action, _, _, _, _ in
            [SQLITE_SELECT, SQLITE_READ, SQLITE_FUNCTION, SQLITE_RECURSIVE].contains(action) ? SQLITE_OK : SQLITE_DENY
        }, nil)
        var statement: OpaquePointer?
        defer { sqlite3_finalize(statement) }
        guard sqlite3_prepare_v2(db, sql, -1, &statement, nil) == SQLITE_OK, let statement else { throw broken(db) }
        for (index, value) in params.enumerated() { try bind(value, to: statement, at: Int32(index + 1)) }
        var rows: [[Any]] = []
        while true {
            switch sqlite3_step(statement) {
            case SQLITE_ROW:
                guard rows.count < maxRows else { throw Failure(code: "failed", message: "too many rows") }
                rows.append((0 ..< sqlite3_column_count(statement)).map { column(statement, $0) })
            case SQLITE_DONE: return rows
            default: throw broken(db)
            }
        }
    }

    private static func broken(_ db: OpaquePointer?) -> Failure {
        Failure(code: "failed", message: "WhatsApp's archive: " + (db.map { String(cString: sqlite3_errmsg($0)) } ?? "not opened"))
    }

    private static func bind(_ value: Any, to statement: OpaquePointer, at index: Int32) throws {
        let copied = unsafeBitCast(-1, to: sqlite3_destructor_type.self)
        let status: Int32
        switch value {
        case is NSNull: status = sqlite3_bind_null(statement, index)
        case let text as String: status = sqlite3_bind_text(statement, index, text, -1, copied)
        case let number as NSNumber where CFNumberIsFloatType(number):
            status = sqlite3_bind_double(statement, index, number.doubleValue)
        case let number as NSNumber: status = sqlite3_bind_int64(statement, index, number.int64Value)
        default: throw Failure(code: "bad-request", message: "a parameter is neither text nor a number")
        }
        guard status == SQLITE_OK else { throw Failure(code: "bad-request", message: "parameter \(index) not accepted") }
    }

    private static func column(_ statement: OpaquePointer, _ index: Int32) -> Any {
        switch sqlite3_column_type(statement, index) {
        case SQLITE_INTEGER: return NSNumber(value: sqlite3_column_int64(statement, index))
        case SQLITE_FLOAT:
            let value = sqlite3_column_double(statement, index)
            return value.isFinite ? NSNumber(value: value) : NSNull()
        case SQLITE_TEXT: return sqlite3_column_text(statement, index).map { String(cString: $0) } ?? ""
        case SQLITE_BLOB:
            let count = Int(sqlite3_column_bytes(statement, index))
            guard count > 0, let bytes = sqlite3_column_blob(statement, index) else { return "" }
            return Data(bytes: bytes, count: count).base64EncodedString()
        default: return NSNull()
        }
    }

    /// A media file by its path in the archive; anything that resolves outside the media folder does not exist.
    static func file(_ path: String, under folder: URL) throws -> Data {
        // Opened once, then asked where it really is and what it is: nothing can change between the check and the read.
        func opened(_ url: URL) throws -> (file: FileHandle, path: String) {
            let descriptor = open(url.path, O_RDONLY | O_NONBLOCK)
            guard descriptor >= 0 else {
                throw errno == EPERM || errno == EACCES
                    ? Failure(code: "needs-disk-access", message: "SHAFT has no Full Disk Access")
                    : Failure(code: "absent", message: "WhatsApp has not downloaded this file to this Mac")
            }
            let file = FileHandle(fileDescriptor: descriptor, closeOnDealloc: true)
            var real = [CChar](repeating: 0, count: Int(MAXPATHLEN))
            guard fcntl(descriptor, F_GETPATH, &real) == 0 else {
                throw Failure(code: "failed", message: "the file's place could not be read")
            }
            return (file, String(decoding: real.prefix { $0 != 0 }.map(UInt8.init(bitPattern:)), as: UTF8.self))
        }
        guard !path.isEmpty else { throw Failure(code: "absent", message: "no such file in WhatsApp's media") }
        let root = try opened(folder), target = try opened(folder.appending(path: path))
        var facts = stat()
        guard target.path.hasPrefix(root.path + "/"), fstat(target.file.fileDescriptor, &facts) == 0,
              facts.st_mode & S_IFMT == S_IFREG else {
            throw Failure(code: "absent", message: "no such file in WhatsApp's media")
        }
        guard facts.st_size <= maxFile, let data = try target.file.read(upToCount: maxFile) else {
            if facts.st_size == 0 { return Data() }
            throw Failure(code: "too-large", message: "the file is larger than \(maxFile / 1_000_000) MB")
        }
        return data
    }

    // MARK: JSON

    private static func object(_ data: Data) throws -> [String: Any] {
        guard let found = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            throw Failure(code: "bad-request", message: "the request is not a JSON object")
        }
        return found
    }

    private static func json(_ value: [String: Any]) -> Data {
        (try? JSONSerialization.data(withJSONObject: value)) ?? Data(#"{"error":"failed","message":"unwritable answer"}"#.utf8)
    }
}
