import Foundation
import Observation
import SHAFTKit

/// An instance's stored keys (`GET|POST /app/v1/keys/<instance>`, `POST /app/v1/keys/<instance>/delete`).
/// Holds metadata only. The forms own typed secrets.
@MainActor
@Observable
final class InstanceKeysStore {
    enum Outcome: Equatable {
        case saved(String)
        case exists(String)
        case failed(String)
    }

    enum LoginOutcome: Equatable {
        case saved
        case needsCode(String?)
        case problem(String)
        case warning(String)
        case changed(String)
        case failed(String)
    }

    enum AccountOutcome: Equatable {
        case saved
        case failed(String)
    }

    enum RevealOutcome: Equatable {
        case revealed(InstanceAccountSecret)
        case failed(String)
    }

    static let newerServerMessage = "This needs a newer SHAFT server."
    private static let changedLoginMessage = "What this login asks for has changed."

    let instance: String
    private(set) var keys: [InstanceKey]?
    private(set) var loading = false
    private(set) var loadError: String?
    private(set) var unsupported = false
    private(set) var saving = false
    private(set) var deleting: String?
    private(set) var outcome: Outcome?
    private(set) var deleteError: String?

    @ObservationIgnored private let client: APIClient
    @ObservationIgnored private var loadGeneration = 0

    init(client: APIClient, instance: String) {
        self.client = client
        self.instance = instance
    }

    func load() async {
        await load(redacting: "")
    }

    private func load(redacting secret: String) async {
        loadGeneration += 1
        let generation = loadGeneration
        loading = true
        defer { if generation == loadGeneration { loading = false } }
        do {
            let answer = try await client.instanceKeys(instance)
            guard generation == loadGeneration else { return }
            keys = redactingProblems(in: answer.keys, secret: secret)
            loadError = nil
            unsupported = false
        } catch {
            guard generation == loadGeneration, !APIError.isCancellation(error) else { return }
            let failure = APIError.from(error)
            if failure?.status == 404 {
                unsupported = true
                loadError = Self.newerServerMessage
            } else {
                unsupported = false
                loadError = message(failure?.message ?? error.localizedDescription,
                                    fallback: "Couldn't load the keys.", redacting: secret)
            }
        }
    }

    @discardableResult
    func save(name: String, value: String, hosts: [String], header: String? = nil, scheme: String? = nil,
              replace: Bool = false) async -> Outcome {
        guard !saving else { return .failed("Another save is already running.") }
        saving = true
        outcome = nil
        defer { saving = false }
        do {
            let answer = try await client.setInstanceKey(instance, name: name, value: value, hosts: hosts,
                                                         header: header, scheme: scheme, replace: replace)
            show(answer)
            let result = Outcome.saved(name)
            outcome = result
            return result
        } catch {
            guard !APIError.isCancellation(error) else { return .failed("Cancelled.") }
            let failure = APIError.from(error)
            let result: Outcome
            if failure?.code == "exists" {
                result = .exists(failure?.message ?? "A key named \(name) already exists.")
            } else if failure?.status == 404 {
                result = .failed(Self.newerServerMessage)
            } else {
                result = .failed(failure?.message ?? error.localizedDescription)
            }
            outcome = result
            return result
        }
    }

    @discardableResult
    func fillLogin(name: String, username: String, password: String, digest: String,
                   cloud: Bool = false, account: Bool = false) async -> LoginOutcome {
        await changeLogin(name: name, redacting: password, fallback: "Couldn't save the login.",
                          warningFallback: "Saved, but the service could not be reached.") {
            try await client.fillInstanceLogin(instance, name: name, username: username,
                                               password: password, digest: digest, cloud: cloud,
                                               account: account)
        } result: { login, warning in
            signInOutcome(login, warning: warning)
        }
    }

    func sendCode(name: String) async -> LoginOutcome {
        await changeLogin(name: name, fallback: "Couldn't send the code.") {
            try await client.sendInstanceLoginCode(instance, name: name)
        } result: { login, warning in
            signInOutcome(login, warning: warning)
        }
    }

    func enterCode(name: String, code: String) async -> LoginOutcome {
        await changeLogin(name: name, redacting: code, fallback: "Couldn't sign in with the code.") {
            try await client.enterInstanceLoginCode(instance, name: name, code: code)
        } result: { login, warning in
            signInOutcome(login, warning: warning)
        }
    }

    private func signInOutcome(_ login: InstanceKeyLogin?, warning: String?) -> LoginOutcome {
        if let warning { return .warning(warning) }
        switch login?.state {
        case "code": return .needsCode(login?.problem)
        case "failed": return .problem(login?.problem ?? "The service refused the sign-in.")
        case "ready": return .saved
        default: return .failed("The server did not confirm the sign-in.")
        }
    }

    func findDevices(name: String) async -> LoginOutcome {
        await changeLogin(name: name) {
            try await client.findInstanceDevices(instance, name: name)
        } result: { login, warning in
            if login?.state == "changed" || login?.state == "waiting" || login?.state == "code" {
                return .changed(warning ?? Self.changedLoginMessage)
            }
            if let warning { return .warning(warning) }
            guard login?.cloud != nil else {
                return .failed("The server did not return this login's devices.")
            }
            return .saved
        }
    }

    func setDevices(name: String, digest: String, devices: [String], commands: Bool) async -> LoginOutcome {
        await changeLogin(name: name) {
            try await client.setInstanceDevices(instance, name: name, digest: digest,
                                                devices: devices, commands: commands)
        } result: { login, warning in
            guard let login, let cloud = login.cloud, login.digest == digest,
                  Set(cloud.devices.filter(\.allowed).map(\.id)) == Set(devices),
                  cloud.commands == commands else {
                return .failed("The server did not keep this choice. Look at it again.")
            }
            if let warning { return .warning(warning) }
            return .saved
        }
    }

    private func changeLogin(name: String, redacting secret: String = "", fallback: String? = nil,
                             warningFallback: String = "The service could not be reached.",
                             request: @MainActor () async throws -> InstanceKeys,
                             result: (InstanceKeyLogin?, String?) -> LoginOutcome) async -> LoginOutcome {
        guard !saving, deleting == nil else { return .failed("Another change is already running.") }
        saving = true
        defer { saving = false }
        do {
            var answer = try await request()
            answer.keys = redactingProblems(in: answer.keys, secret: secret)
            let warning = answer.warning.map {
                message($0, fallback: warningFallback, redacting: secret)
            }
            show(answer)
            return result(answer.keys.first(where: { $0.name == name })?.login, warning)
        } catch {
            guard !APIError.isCancellation(error) else { return .failed("Cancelled.") }
            let failure = APIError.from(error)
            if failure?.status == 409, failure?.code == "changed" {
                await load(redacting: secret)
                return .changed(message(failure?.message, fallback: Self.changedLoginMessage, redacting: secret))
            }
            if failure?.status == 404 { return .failed(Self.newerServerMessage) }
            let detail = failure?.message ?? error.localizedDescription
            return .failed(message(detail, fallback: fallback ?? detail, redacting: secret))
        }
    }

    private func message(_ text: String?, fallback: String, redacting secret: String) -> String {
        guard let text, secret.isEmpty || !text.contains(secret) else { return fallback }
        return text
    }

    private func redactingProblems(in keys: [InstanceKey], secret: String) -> [InstanceKey] {
        guard !secret.isEmpty else { return keys }
        return keys.map { key in
            guard let problem = key.login?.problem else { return key }
            var key = key
            key.login?.problem = message(problem, fallback: "The service refused the sign-in.", redacting: secret)
            return key
        }
    }

    /// Fetch an instance-created account's user name and password on demand. Returned to the caller and never stored.
    func revealAccount(name: String) async -> RevealOutcome {
        do {
            let secret = try await client.revealInstanceAccount(instance, name: name)
            return .revealed(secret)
        } catch {
            guard !APIError.isCancellation(error) else { return .failed("Cancelled.") }
            let failure = APIError.from(error)
            if Self.isMissingRoute(failure) {
                return .failed(Self.newerServerMessage)
            }
            return .failed(failure?.message ?? error.localizedDescription)
        }
    }

    /// Change an instance-created account's user name and/or password. Nil fields keep their stored values.
    @discardableResult
    func changeAccount(name: String, username: String?, password: String?) async -> AccountOutcome {
        guard !saving, deleting == nil else { return .failed("Another change is already running.") }
        saving = true
        defer { saving = false }
        let secret = password ?? ""
        do {
            var answer = try await client.changeInstanceAccount(instance, name: name,
                                                                username: username, password: password)
            answer.keys = redactingProblems(in: answer.keys, secret: secret)
            show(answer)
            return .saved
        } catch {
            guard !APIError.isCancellation(error) else { return .failed("Cancelled.") }
            let failure = APIError.from(error)
            if Self.isMissingRoute(failure) {
                return .failed(Self.newerServerMessage)
            }
            let detail = failure?.message ?? error.localizedDescription
            return .failed(message(detail, fallback: "Couldn't save the account.", redacting: secret))
        }
    }

    private static func isMissingRoute(_ failure: APIError?) -> Bool {
        guard let failure, failure.status == 404 else { return false }
        guard failure.code == "not_found" else { return true }
        let text = failure.message.trimmingCharacters(in: .whitespacesAndNewlines)
        return text.isEmpty || text.hasPrefix("Nothing at ")
    }

    @discardableResult
    func delete(name: String) async -> Bool {
        guard deleting == nil, !saving else { return false }
        deleting = name
        deleteError = nil
        defer { deleting = nil }
        do {
            let answer = try await client.deleteInstanceKey(instance, name: name)
            show(answer)
            return true
        } catch {
            if !APIError.isCancellation(error) {
                deleteError = APIError.from(error)?.message ?? error.localizedDescription
            }
            return false
        }
    }

    /// The list a change answered with: newer than any load still on its way, which is dropped.
    private func show(_ answer: InstanceKeys) {
        loadGeneration += 1
        loading = false
        keys = answer.keys
        loadError = nil
        unsupported = false
    }

    func clearDeleteError() {
        deleteError = nil
    }
}

@MainActor
@Observable
final class InstanceLoginForm {
    let name: String
    private(set) var address: String?
    private(set) var login: InstanceKeyLogin
    var username = ""
    var password = ""
    var code = ""
    private(set) var showsCode: Bool
    private(set) var choosingDevices = false
    private(set) var message: String?
    private(set) var hasWarning = false
    private var needsReload = false

    init(key: InstanceKey, login: InstanceKeyLogin) {
        name = key.name
        address = key.address
        self.login = login
        showsCode = login.state == "code"
        if showsCode || login.state == "failed" { message = login.problem }
    }

    var usesAccount: Bool { login.account?.isEmpty == false }
    var hasStoredUsername: Bool { address?.isEmpty == false }
    var hasStoredPassword: Bool { !usesAccount && login.needs.contains("password") && login.state != "waiting" }

    private var trimmedUsername: String {
        username.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    private var trimmedCode: String {
        code.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    var codeInstructions: String {
        guard let code = login.code else { return "Enter your one-time code." }
        guard code.sends else { return "Enter the code from your authenticator app." }
        return code.sent
            ? "\(login.hosts.joined(separator: ", ")) has sent you a code, usually by email or text message."
            : "No code has been sent yet."
    }

    func canSendCode(saving: Bool) -> Bool {
        showsCode && !saving && !needsReload && login.code?.sends == true
    }

    func canEnterCode(saving: Bool) -> Bool {
        showsCode && !saving && !needsReload && !trimmedCode.isEmpty
    }

    func changeSignInDetails() {
        clearSecret()
        message = nil
        showsCode = false
    }

    func canSave(saving: Bool) -> Bool {
        // No digest: what the server holds is damaged, and only Delete helps.
        guard !showsCode, !saving, !needsReload, !hasWarning, !login.digest.isEmpty else { return false }
        guard login.state == "waiting" else { return true }
        if usesAccount { return true }
        return (!login.needs.contains("username") || !trimmedUsername.isEmpty)
            && (!login.needs.contains("password") || !password.isEmpty)
    }

    func clearSecret() {
        password = ""
        code = ""
    }

    func cancel() {
        clearSecret()
        message = nil
    }

    func submit(to store: InstanceKeysStore) async -> Bool {
        guard canSave(saving: store.saving) else { return false }
        message = nil
        let sentUsername = usesAccount ? "" : trimmedUsername
        let sentPassword = usesAccount ? "" : password
        let result = await store.fillLogin(name: name, username: sentUsername, password: sentPassword,
                                           digest: login.digest, cloud: login.cloud != nil,
                                           account: usesAccount)
        switch result {
        case .saved:
            clearSecret()
            update(from: store)
            choosingDevices = login.cloud != nil
            return true
        case .needsCode(let problem):
            clearSecret()
            update(from: store)
            showsCode = true
            message = problem
        case .warning(let warning):
            clearSecret()
            update(from: store)
            if login.state == "code" {   // saved: the code page is where to try again
                showsCode = true
            } else {
                hasWarning = true
            }
            message = warning
        case .problem(let problem):
            clearSecret()
            username = ""
            update(from: store)
            message = problem
        case .changed(let change):
            clearSecret()
            username = ""
            reviewChange(change, from: store)
        case .failed(let failure):
            message = failure
        }
        return false
    }

    func sendCode(to store: InstanceKeysStore) async -> Bool {
        guard canSendCode(saving: store.saving) else { return false }
        code = ""
        message = nil
        let result = await store.sendCode(name: name)
        return handleCode(result, from: store)
    }

    func enterCode(to store: InstanceKeysStore) async -> Bool {
        guard canEnterCode(saving: store.saving) else { return false }
        let submittedCode = trimmedCode
        code = ""
        message = nil
        let result = await store.enterCode(name: name, code: submittedCode)
        return handleCode(result, from: store)
    }

    private func handleCode(_ result: InstanceKeysStore.LoginOutcome, from store: InstanceKeysStore) -> Bool {
        switch result {
        case .saved:
            update(from: store)
            choosingDevices = login.cloud != nil
            return true
        case .needsCode(let problem):
            update(from: store)
            message = problem
        case .problem(let problem):
            update(from: store)
            message = problem
            choosingDevices = login.state == "failed" && login.cloud != nil
            return choosingDevices
        case .warning(let warning):
            update(from: store)
            message = warning
        case .changed(let change):
            reviewChange(change, from: store)
        case .failed(let failure):
            message = failure
        }
        return false
    }

    private func reviewChange(_ change: String, from store: InstanceKeysStore) {
        let previousDigest = login.digest
        update(from: store)
        needsReload = login.digest == previousDigest
        if !needsReload { showsCode = login.state == "code" }
        message = needsReload ? change + " Close this sheet and reload the keys before trying again." : change
    }

    private func update(from store: InstanceKeysStore) {
        guard store.loadError == nil, let key = store.keys?.first(where: { $0.name == name }),
              let login = key.login else { return }
        address = key.address
        self.login = login
    }
}

@MainActor
@Observable
final class InstanceDevicesForm {
    let name: String
    private var login: InstanceKeyLogin
    private var needsReload = false
    private(set) var cloud: InstanceKeyCloud
    private(set) var message: String?
    var allowed: Set<String>
    var commands: Bool

    init(name: String, login: InstanceKeyLogin, cloud: InstanceKeyCloud) {
        self.name = name
        self.login = login
        self.cloud = cloud
        if login.state == "failed" { message = login.problem }
        allowed = Set(cloud.devices.filter(\.allowed).map(\.id))
        commands = cloud.commands
    }

    var commandActions: [InstanceKeyCloud.Action] { cloud.actions.filter { $0.kind != "read" } }

    func canFind(saving: Bool) -> Bool {
        !saving && (login.state == "ready" || login.state == "failed")
    }

    func canSave(saving: Bool) -> Bool {
        canFind(saving: saving) && !needsReload && !login.digest.isEmpty
    }

    func find(to store: InstanceKeysStore) async {
        guard canFind(saving: store.saving) else { return }
        message = nil
        switch await store.findDevices(name: name) {
        case .saved:
            update(from: store, keepChoices: !needsReload)
        case .warning(let warning), .problem(let warning):
            update(from: store, keepChoices: !needsReload)
            message = warning
        case .needsCode(let problem):
            reviewChange(problem ?? "This sign-in needs a code.", from: store)
        case .changed(let change):
            reviewChange(change, from: store)
        case .failed(let failure):
            message = failure
        }
    }

    func submit(to store: InstanceKeysStore) async -> Bool {
        guard canSave(saving: store.saving) else { return false }
        message = nil
        let devices = cloud.devices.map(\.id).filter { allowed.contains($0) }
        switch await store.setDevices(name: name, digest: login.digest, devices: devices,
                                      commands: !commandActions.isEmpty && commands) {
        case .saved:
            return true
        case .needsCode(let problem):
            reviewChange(problem ?? "This sign-in needs a code.", from: store)
        case .changed(let change):
            reviewChange(change, from: store)
        case .warning(let failure), .problem(let failure), .failed(let failure):
            message = failure
        }
        return false
    }

    private func reviewChange(_ change: String, from store: InstanceKeysStore) {
        let previousDigest = login.digest
        update(from: store, keepChoices: false)
        needsReload = login.digest == previousDigest
        let state = store.keys?.first(where: { $0.name == name })?.login?.state ?? login.state
        message = (state == "changed" || state == "waiting" || state == "code")
            ? change + " Open the login to review the new sign-in."
            : change
    }

    private func update(from store: InstanceKeysStore, keepChoices: Bool) {
        guard store.loadError == nil, let login = store.keys?.first(where: { $0.name == name })?.login,
              let cloud = login.cloud else {
            needsReload = true
            return
        }
        if keepChoices && self.login.digest == login.digest {
            allowed.formIntersection(cloud.devices.map(\.id))
        } else {
            allowed = Set(cloud.devices.filter(\.allowed).map(\.id))
            commands = cloud.commands
        }
        self.login = login
        self.cloud = cloud
        needsReload = false
    }
}

/// Form state for the Add / Replace Key sheet. Owns the typed secret value and clears it on success, cancel, and close.
@MainActor
@Observable
final class InstanceKeyForm {
    var name: String
    var value = ""
    var hostsText: String
    var header: String
    var scheme: String
    let isReplacing: Bool
    private(set) var existingConflict: String?
    private(set) var error: String?

    init(replacing key: InstanceKey? = nil) {
        if let key {
            name = key.name
            hostsText = key.hosts.joined(separator: ", ")
            header = key.header
            scheme = key.scheme
            isReplacing = true
        } else {
            name = ""
            hostsText = ""
            header = "Authorization"
            scheme = "Bearer"
            isReplacing = false
        }
    }

    var trimmedName: String {
        name.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    var parsedHosts: [String] {
        Self.parseHosts(hostsText)
    }

    var hasCustomAdvanced: Bool {
        header != "Authorization" || scheme != "Bearer"
    }

    func canSave(saving: Bool) -> Bool {
        !saving
            && !trimmedName.isEmpty
            && !value.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            && !parsedHosts.isEmpty
    }

    func nameDidChange() {
        existingConflict = nil
    }

    func clearSecret() {
        value = ""
    }

    func cancel() {
        value = ""
        existingConflict = nil
        error = nil
    }

    @discardableResult
    func submit(to store: InstanceKeysStore, replace: Bool = false) async -> Bool {
        guard canSave(saving: store.saving) else { return false }
        error = nil
        if replace { existingConflict = nil }
        let trimmedHeader = header.trimmingCharacters(in: .whitespacesAndNewlines)
        let trimmedScheme = scheme.trimmingCharacters(in: .whitespacesAndNewlines)
        let trimmedValue = value.trimmingCharacters(in: .whitespacesAndNewlines)
        let result = await store.save(
            name: trimmedName,
            value: trimmedValue,
            hosts: parsedHosts,
            header: trimmedHeader.isEmpty ? nil : trimmedHeader,
            scheme: trimmedScheme,
            replace: isReplacing || replace
        )
        switch result {
        case .saved:
            value = ""
            existingConflict = nil
            error = nil
            return true
        case .exists(let message):
            existingConflict = message
            error = nil
            return false
        case .failed(let message):
            error = message
            existingConflict = nil
            return false
        }
    }

    static func parseHosts(_ text: String) -> [String] {
        var separators = CharacterSet.whitespacesAndNewlines
        separators.insert(charactersIn: ",")
        return text.components(separatedBy: separators).filter { !$0.isEmpty }
    }

    /// Formats the server's `created` string (ISO-8601 with or without offset) for display.
    static func formatCreated(_ raw: String?) -> String? {
        guard let raw, !raw.isEmpty else { return nil }
        if let stamped = SHAFTJSON.parseStamp(raw) {
            return stamped.formatted(date: .abbreviated, time: .shortened)
        }
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.timeZone = .current
        for format in ["yyyy-MM-dd'T'HH:mm:ss.SSSSSS", "yyyy-MM-dd'T'HH:mm:ss", "yyyy-MM-dd HH:mm:ss"] {
            formatter.dateFormat = format
            if let date = formatter.date(from: raw) {
                return date.formatted(date: .abbreviated, time: .shortened)
            }
        }
        return raw
    }
}

/// Form state for the instance-created account sheet. Holds any revealed password on demand only and clears it on hide,
/// disappear, background, cancel and save.
@MainActor
@Observable
final class InstanceAccountForm {
    let name: String
    private(set) var hosts: [String]
    private(set) var currentUsername: String
    private(set) var state: String
    private(set) var created: String?
    private(set) var revealedPassword: String?
    private(set) var revealing = false
    private(set) var revealError: String?
    var username = ""
    var newPassword = ""
    private(set) var saveError: String?
    @ObservationIgnored private var revealGeneration = 0

    init(key: InstanceKey) {
        name = key.name
        hosts = key.hosts
        currentUsername = key.address ?? ""
        state = key.account?.state ?? ""
        created = key.created
    }

    var trimmedUsername: String {
        username.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    var hasUnsavedInput: Bool {
        !trimmedUsername.isEmpty || !newPassword.isEmpty
    }

    func canSave(saving: Bool) -> Bool {
        !saving && hasUnsavedInput
    }

    @discardableResult
    func reveal(from store: InstanceKeysStore) async -> Bool {
        if revealedPassword != nil { return true }
        guard !revealing else { return false }
        revealGeneration += 1
        let generation = revealGeneration
        revealing = true
        revealError = nil
        defer { if generation == revealGeneration { revealing = false } }
        let result = await store.revealAccount(name: name)
        guard generation == revealGeneration, !Task.isCancelled else { return false }
        switch result {
        case .revealed(let secret):
            currentUsername = secret.username
            revealedPassword = secret.password
            return true
        case .failed(let message):
            revealError = message
            return false
        }
    }

    /// Copy the password to the clipboard, fetching it on demand without exposing it in the form when still hidden.
    @discardableResult
    func copyPassword(from store: InstanceKeysStore, write: @MainActor (String) -> Bool) async -> Bool {
        revealError = nil
        if let password = revealedPassword {
            guard write(password) else {
                revealError = "Couldn't copy the password."
                return false
            }
            return true
        }
        guard !revealing else { return false }
        revealGeneration += 1
        let generation = revealGeneration
        revealing = true
        defer { if generation == revealGeneration { revealing = false } }
        let result = await store.revealAccount(name: name)
        guard generation == revealGeneration, !Task.isCancelled else { return false }
        switch result {
        case .revealed(let secret):
            currentUsername = secret.username
            guard write(secret.password) else {
                revealError = "Couldn't copy the password."
                return false
            }
            return true
        case .failed(let message):
            revealError = message
            return false
        }
    }

    func hide() {
        revealGeneration += 1
        revealing = false
        revealedPassword = nil
        revealError = nil
    }

    func clearSecret() {
        hide()
        newPassword = ""
    }

    func cancel() {
        clearSecret()
        username = ""
        saveError = nil
    }

    @discardableResult
    func submit(to store: InstanceKeysStore) async -> Bool {
        guard canSave(saving: store.saving) else { return false }
        saveError = nil
        let sentUsername = trimmedUsername.isEmpty ? nil : trimmedUsername
        let sentPassword = newPassword.isEmpty ? nil : newPassword
        let result = await store.changeAccount(name: name, username: sentUsername, password: sentPassword)
        switch result {
        case .saved:
            clearSecret()
            username = ""
            update(from: store)
            return true
        case .failed(let message):
            saveError = message
            return false
        }
    }

    private func update(from store: InstanceKeysStore) {
        guard let key = store.keys?.first(where: { $0.name == name }) else { return }
        hosts = key.hosts
        currentUsername = key.address ?? currentUsername
        state = key.account?.state ?? state
        created = key.created
    }

    static func statusLine(for state: String?) -> String {
        switch state {
        case "new": "Not used on the site yet"
        case "used": "Typed on the site, not confirmed yet"
        case "registered": "Registered"
        case let other? where !other.isEmpty: other
        default: "Saved account"
        }
    }
}
