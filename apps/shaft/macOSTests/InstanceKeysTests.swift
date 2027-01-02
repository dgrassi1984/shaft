import Foundation
import SHAFTKit
import Testing

@MainActor
struct InstanceKeysTests {
    private nonisolated static let sampleJSON = #"""
    {
      "keys": [
        {
          "name": "drive",
          "kind": "google",
          "hosts": ["docs.googleapis.com", "www.googleapis.com"],
          "header": "Authorization",
          "scheme": "Bearer",
          "address": "assistant@example.com",
          "created": "2026-10-19T17:43:55"
        },
        {
          "name": "github",
          "kind": "key",
          "hosts": ["api.github.com"],
          "header": "Authorization",
          "scheme": "Bearer",
          "address": null,
          "created": "2026-12-19T11:51:32"
        }
      ]
    }
    """#

    private nonisolated static func loginJSON(state: String, digest: String = "original",
                                             host: String = "api.petshop.example", code: String = "null",
                                             needs: String = #"["username","password"]"#,
                                             problem: String? = nil, warning: String = "null") -> String {
        let address = state == "waiting" ? "null" : #""operator""#
        let problem = problem ?? (state == "failed" ? #""The service refused the sign-in.""# : "null")
        return """
        {"keys":[{"name":"petshop","kind":"login","address":\(address),"login":{
          "state":"\(state)","needs":\(needs),"uses":["user name, as typed","password, MD5"],
          "digest":"\(digest)","hosts":["\(host)"],"problem":\(problem),"code":\(code)
        }}],"warning":\(warning)}
        """
    }

    private nonisolated static func cloudJSON(state: String = "ready", digest: String = "original",
                                             devices: String = "[]", hasCommand: Bool = true,
                                             commands: Bool = false, warning: String = "null",
                                             code: String = "null", problem: String = "null") -> String {
        let actions = hasCommand
            ? #"[{"name":"dock","kind":"command","about":"Return to the dock","sends":"{}","unsure":false}]"#
            : "[]"
        return """
        {"keys":[{"name":"roverbot","kind":"login","login":{
          "state":"\(state)","needs":["username","password"],"uses":[],"digest":"\(digest)","hosts":["api.example.com"],
          "code":\(code),"problem":\(problem),"cloud":{"servers":["mqtt.example.com:8883"],"wire":["publishes to a/‹device›"],
            "actions":\(actions),"devices":\(devices),"commands":\(commands)}
        }}],"warning":\(warning)}
        """
    }

    private func makeLoginForm() throws -> InstanceLoginForm {
        let data = Data(Self.loginJSON(state: "waiting").utf8)
        let keys = try SHAFTJSON.decoder().decode(InstanceKeys.self, from: data)
        let row = try #require(keys.keys.first)
        return InstanceLoginForm(key: row, login: try #require(row.login))
    }

    private func makeStore(_ server: SetupStub, instance: String = "wisp") -> InstanceKeysStore {
        let client = APIClient(credential: server.credential, session: server.session)
        return InstanceKeysStore(client: client, instance: instance)
    }

    @Test func loginRequiresWaitingFieldsAndClearsPasswordOnSaveCancelAndClose() async throws {
        let server = SetupStub()
        server.answer { _ in .init(200, Self.loginJSON(state: "ready")) }
        let store = makeStore(server)
        let form = try makeLoginForm()
        #expect(!form.canSave(saving: false))
        form.username = "   "
        form.password = "  sample password  "
        #expect(!form.canSave(saving: false))
        form.username = "  operator  "
        #expect(form.canSave(saving: false))
        #expect(!form.canSave(saving: true))

        #expect(await form.submit(to: store))
        #expect(form.password.isEmpty)
        #expect(store.keys?.first?.login?.state == "ready")
        let request = try #require(server.requests.first)
        #expect(request.json?["username"] as? String == "operator")
        #expect(request.json?["password"] as? String == "  sample password  ")
        #expect(request.json?["cloud"] == nil)

        form.password = "sample"
        form.cancel()
        #expect(form.password.isEmpty)
        form.password = "sample"
        form.clearSecret()
        #expect(form.password.isEmpty)
    }

    @Test func usernameOnlySaveOpensCodePageAndRefusedCodeCanBeRetried() async throws {
        let server = SetupStub()
        let store = makeStore(server)
        let needs = #"["username"]"#
        let waiting = Self.loginJSON(state: "waiting", code: #"{"sends":true,"sent":false}"#, needs: needs)
        let row = try #require(SHAFTJSON.decoder().decode(InstanceKeys.self, from: Data(waiting.utf8)).keys.first)
        let form = InstanceLoginForm(key: row, login: try #require(row.login))
        #expect(!form.showsCode)
        #expect(!form.hasStoredPassword)
        #expect(!form.canSave(saving: false))
        form.username = "operator"
        #expect(form.canSave(saving: false))

        let sent = #"{"sends":true,"sent":true}"#
        server.answer { _ in .init(200, Self.loginJSON(state: "code", code: sent, needs: needs)) }
        #expect(await form.submit(to: store) == false)
        #expect(form.showsCode)
        #expect(!form.hasStoredPassword)
        #expect(!form.canSave(saving: false))
        #expect(form.codeInstructions == "api.petshop.example has sent you a code, usually by email or text message.")
        #expect(server.requests.map(\.path) == ["/app/v1/keys/wisp/login"])

        server.answer { _ in
            .init(200, Self.loginJSON(state: "code", code: sent, needs: needs, problem: #""Code 000000 refused.""#))
        }
        form.code = " 000000 "
        #expect(await form.enterCode(to: store) == false)
        #expect(form.code.isEmpty)
        #expect(form.showsCode)
        #expect(form.message == "The service refused the sign-in.")
        #expect(store.keys?.first?.login?.problem == form.message)
        #expect(server.requests.last?.json?["code"] as? String == "000000")

        server.answer { _ in .init(200, Self.loginJSON(state: "ready", needs: needs)) }
        form.code = " A012B "
        #expect(await form.enterCode(to: store))
        #expect(form.code.isEmpty)
        #expect(form.message == nil)
        #expect(!form.choosingDevices)
        #expect(form.login.state == "ready")
        #expect(server.requests.last?.json?["code"] as? String == "A012B")
    }

    @Test func openingCodePageDoesNotSendAndWarningsAllowAnotherTry() async throws {
        let server = SetupStub()
        let store = makeStore(server)
        let pending = Self.loginJSON(state: "code", code: #"{"sends":true,"sent":false}"#,
                                     problem: #""The service could not send a code.""#)
        let row = try #require(SHAFTJSON.decoder().decode(InstanceKeys.self, from: Data(pending.utf8)).keys.first)
        let form = InstanceLoginForm(key: row, login: try #require(row.login))
        #expect(form.showsCode)
        #expect(form.message == "The service could not send a code.")
        #expect(form.codeInstructions == "No code has been sent yet.")
        #expect(form.canSendCode(saving: false))
        #expect(server.requests.isEmpty)
        form.code = " \n "
        #expect(!form.canEnterCode(saving: false))

        let sent = #"{"sends":true,"sent":true}"#
        server.answer { _ in .init(200, Self.loginJSON(state: "code", code: sent)) }
        #expect(await form.sendCode(to: store) == false)
        #expect(form.code.isEmpty)
        #expect(form.login.code?.sent == true)
        #expect(form.message == nil)
        #expect(server.requests.last?.json as? [String: String] == ["name": "petshop"])

        server.answer { _ in
            .init(200, Self.loginJSON(state: "code", code: sent, warning: #""Try X23A again shortly.""#))
        }
        form.code = "X23A"
        #expect(await form.enterCode(to: store) == false)
        #expect(form.code.isEmpty)
        #expect(form.message == "The service could not be reached.")
        #expect(!form.hasWarning)
        form.code = "next"
        #expect(form.canEnterCode(saving: false))
        form.cancel()
        #expect(form.code.isEmpty)
        form.code = "next"
        form.clearSecret()
        #expect(form.code.isEmpty)
        form.code = "next"
        form.changeSignInDetails()
        #expect(!form.showsCode)
        #expect(form.code.isEmpty)
        #expect(form.canSave(saving: false))
    }

    @Test(arguments: ["ready", "failed"])
    func authenticatorCodeContinuesToDevicesAfterSignIn(state: String) async throws {
        let server = SetupStub()
        let store = makeStore(server)
        let authenticator = #"{"sends":false,"sent":false}"#
        let waiting = Self.cloudJSON(state: "waiting", code: authenticator)
        let row = try #require(SHAFTJSON.decoder().decode(InstanceKeys.self, from: Data(waiting.utf8)).keys.first)
        let form = InstanceLoginForm(key: row, login: try #require(row.login))
        form.username = "operator"
        form.password = "sample"
        server.answer { _ in .init(200, Self.cloudJSON(state: "code", code: authenticator)) }
        #expect(await form.submit(to: store) == false)
        #expect(form.showsCode)
        #expect(form.password.isEmpty)
        #expect(form.codeInstructions == "Enter the code from your authenticator app.")
        #expect(!form.canSendCode(saving: false))
        #expect(!form.choosingDevices)

        let problem = state == "failed" ? #""Devices could not be read.""# : "null"
        server.answer { _ in
            .init(200, Self.cloudJSON(state: state, code: authenticator, problem: problem))
        }
        form.code = "X23A"
        #expect(await form.enterCode(to: store))
        #expect(form.choosingDevices)
        #expect(form.login.state == state)
        let devices = InstanceDevicesForm(name: form.name, login: form.login, cloud: try #require(form.login.cloud))
        #expect(devices.canFind(saving: false))
        #expect(devices.message == (state == "failed" ? "Devices could not be read." : nil))
    }

    @Test func rejectedSignInStaysOpenForCorrectionAndWarningStaysOpenForClosing() async throws {
        let server = SetupStub()
        server.answer { _ in .init(200, Self.loginJSON(state: "failed")) }
        let store = makeStore(server)
        let form = try makeLoginForm()
        form.username = "operator"
        form.password = "wrong"
        #expect(await form.submit(to: store) == false)
        #expect(form.message == "The service refused the sign-in.")
        #expect(form.password.isEmpty)
        #expect(form.login.state == "failed")
        #expect(form.canSave(saving: false))

        server.answer { _ in
            .init(200, #"{"keys":[],"warning":"Saved, but the service could not be reached."}"#)
        }
        form.password = "corrected"
        #expect(await form.submit(to: store) == false)
        #expect(form.message == "Saved, but the service could not be reached.")
        #expect(form.hasWarning)
        #expect(form.password.isEmpty)
        #expect(!form.canSave(saving: false))
        #expect(server.requests.last?.json?["username"] as? String == "")
    }

    @Test func staleRecipeReloadsAndShowsNewHostsBeforeAnotherSave() async throws {
        let server = SetupStub()
        server.answer { request in
            if request.method == "GET" {
                return .init(200, Self.loginJSON(state: "changed", digest: "updated", host: "login.petshop.example"))
            }
            if request.json?["digest"] as? String == "updated" {
                return .init(200, Self.loginJSON(state: "ready", digest: "updated", host: "login.petshop.example"))
            }
            return .init(409, #"{"error":{"code":"changed","message":"Review the changed sign-in."}}"#)
        }
        let store = makeStore(server)
        let form = try makeLoginForm()
        form.username = "operator"
        form.password = "stale password"

        #expect(await form.submit(to: store) == false)
        #expect(server.requests.map(\.method) == ["POST", "GET"])
        #expect(form.message == "Review the changed sign-in.")
        #expect(form.password.isEmpty)
        #expect(form.login.hosts == ["login.petshop.example"])
        #expect(form.login.digest == "updated")

        #expect(await form.submit(to: store))
        #expect(server.requests.last?.json as? [String: String] == [
            "name": "petshop", "username": "", "password": "", "digest": "updated",
        ])
    }

    @Test func loginRefusalsAndOlderServerErrorsDoNotExposePassword() async {
        let server = SetupStub()
        let store = makeStore(server)
        server.answer { _ in .init(404, #"{"error":{"code":"not_found","message":"Unknown route."}}"#) }
        #expect(await store.fillLogin(name: "petshop", username: "operator", password: "pass", digest: "original")
                == .failed(InstanceKeysStore.newerServerMessage))

        server.answer { _ in .init(400, #"{"error":{"code":"bad_request","message":"Invalid: typed secret"}}"#) }
        #expect(await store.fillLogin(name: "petshop", username: "operator", password: "typed secret", digest: "original")
                == .failed("Couldn't save the login."))
    }

    @Test func codeRefusalDoesNotExposeTheCodeInAnError() async {
        let server = SetupStub()
        let store = makeStore(server)
        server.answer { _ in .init(400, #"{"error":{"code":"bad_request","message":"Invalid: X23A"}}"#) }
        #expect(await store.enterCode(name: "petshop", code: "X23A") == .failed("Couldn't sign in with the code."))
    }

    @Test func cloudSignInLoadsDevicesAndSavesOnlySelectedIDs() async throws {
        let server = SetupStub()
        let store = makeStore(server)
        let waiting = try SHAFTJSON.decoder().decode(InstanceKeys.self, from: Data(Self.cloudJSON(state: "waiting").utf8))
        let row = try #require(waiting.keys.first)
        let form = InstanceLoginForm(key: row, login: try #require(row.login))
        let first = #"{"id":"abc","name":"Kitchen robot","allowed":false}"#
        let second = #"{"id":"xyz","name":"Hall robot","allowed":false}"#
        server.answer { request in
            if request.path.hasSuffix("/login") {
                return .init(200, Self.cloudJSON(devices: "[\(first)]"))
            }
            return .init(200, Self.cloudJSON(devices: "[\(first),\(second)]", warning: #""Try again shortly.""#))
        }
        form.username = "operator"
        form.password = "sample"
        #expect(await form.submit(to: store))
        #expect(form.password.isEmpty)
        let signIn = try #require(server.requests.first)
        #expect(signIn.json?["cloud"] as? Bool == true)
        let cloud = try #require(form.login.cloud)
        let devices = InstanceDevicesForm(name: form.name, login: form.login, cloud: cloud)
        #expect(devices.cloud.devices.map(\.id) == ["abc"])
        #expect(devices.allowed.isEmpty)
        #expect(!devices.commands)
        #expect(devices.commandActions.map(\.about) == ["Return to the dock"])
        devices.allowed = ["abc"]
        await devices.find(to: store)
        #expect(devices.cloud.devices.map(\.id) == ["abc", "xyz"])
        #expect(devices.allowed == ["abc"])
        #expect(devices.message == "Try again shortly.")
        let find = try #require(server.requests.last)
        #expect((find.method, find.path) == ("POST", "/app/v1/keys/wisp/devices"))
        #expect(find.json as? [String: String] == ["name": "roverbot"])

        let selected = #"{"id":"abc","name":"Kitchen robot","allowed":true}"#
        server.answer { _ in .init(200, Self.cloudJSON(devices: "[\(selected),\(second)]", commands: true)) }
        devices.commands = true
        #expect(await devices.submit(to: store))
        let save = try #require(server.requests.last)
        #expect((save.method, save.path) == ("POST", "/app/v1/keys/wisp/devices"))
        #expect(save.json?["name"] as? String == "roverbot")
        #expect(save.json?["digest"] as? String == "original")
        #expect(save.json?["devices"] as? [String] == ["abc"])
        #expect(save.json?["commands"] as? Bool == true)
    }

    @Test func deviceGrantRequiresTheServerToKeepTheChoice() async {
        let server = SetupStub()
        let store = makeStore(server)
        let saved = #"[{"id":"abc","name":"Kitchen robot","allowed":true}]"#
        server.answer { _ in .init(200, Self.cloudJSON(devices: saved, commands: true)) }

        for (digest, devices, commands) in [("updated", ["abc"], true), ("original", ["xyz"], true),
                                             ("original", ["abc"], false)] {
            #expect(await store.setDevices(name: "roverbot", digest: digest, devices: devices, commands: commands)
                    == .failed("The server did not keep this choice. Look at it again."))
        }
    }

    @Test func changedDeviceGrantReloadsAndRequiresAReviewOfTheNewList() async throws {
        let server = SetupStub()
        let store = makeStore(server)
        let known = #"[{"id":"abc","name":"Kitchen robot","allowed":true}]"#
        let login = try #require(SHAFTJSON.decoder()
            .decode(InstanceKeys.self, from: Data(Self.cloudJSON(devices: known).utf8)).keys.first?.login)
        let form = InstanceDevicesForm(name: "roverbot", login: login, cloud: try #require(login.cloud))
        #expect(form.allowed == ["abc"])
        form.commands = true
        let newDevices = #"[{"id":"xyz","name":"Hall robot","allowed":false}]"#
        let selected = #"[{"id":"xyz","name":"Hall robot","allowed":true}]"#
        server.answer { request in
            if request.method == "GET" {
                return .init(200, Self.cloudJSON(digest: "updated", devices: newDevices, hasCommand: false))
            }
            if request.json?["digest"] as? String == "updated" {
                return .init(200, Self.cloudJSON(digest: "updated", devices: selected, hasCommand: false))
            }
            return .init(409, #"{"error":{"code":"changed","message":"Review the changed login."}}"#)
        }
        #expect(await form.submit(to: store) == false)
        #expect(server.requests.map(\.method) == ["POST", "GET"])
        #expect(form.message == "Review the changed login.")
        #expect(form.cloud.devices.map(\.id) == ["xyz"])
        #expect(form.allowed.isEmpty)
        #expect(!form.commands)
        #expect(form.commandActions.isEmpty)
        form.allowed = ["xyz"]
        form.commands = true
        #expect(await form.submit(to: store))
        #expect(server.requests.last?.json?["devices"] as? [String] == ["xyz"])
        #expect(server.requests.last?.json?["commands"] as? Bool == false)

        server.answer { _ in .init(404, #"{"error":{"code":"not_found","message":"Unknown route."}}"#) }
        #expect(await store.findDevices(name: "roverbot") == .failed(InstanceKeysStore.newerServerMessage))
    }

    @Test func pendingLoginChangeBlocksDeviceGrantUntilSignInIsReviewed() async throws {
        let server = SetupStub()
        let store = makeStore(server)
        let login = try #require(SHAFTJSON.decoder()
            .decode(InstanceKeys.self, from: Data(Self.cloudJSON().utf8)).keys.first?.login)
        let form = InstanceDevicesForm(name: "roverbot", login: login, cloud: try #require(login.cloud))
        server.answer { request in
            if request.method == "GET" {
                return .init(200, Self.cloudJSON(state: "changed", digest: "proposed"))
            }
            return .init(409, #"{"error":{"code":"changed","message":"Review the changed login."}}"#)
        }
        #expect(await form.submit(to: store) == false)
        #expect(form.message == "Review the changed login. Open the login to review the new sign-in.")
        #expect(!form.canSave(saving: false))
        #expect(await form.submit(to: store) == false)
        #expect(server.requests.map(\.method) == ["POST", "GET"])
    }

    @Test(arguments: ["changed", "waiting"])
    func findingDevicesForAnUnapprovedLoginPromptsReview(state: String) async throws {
        let server = SetupStub()
        let store = makeStore(server)
        let login = try #require(SHAFTJSON.decoder()
            .decode(InstanceKeys.self, from: Data(Self.cloudJSON().utf8)).keys.first?.login)
        let form = InstanceDevicesForm(name: "roverbot", login: login, cloud: try #require(login.cloud))
        server.answer { _ in .init(200, Self.cloudJSON(state: state, digest: "proposed")) }

        await form.find(to: store)
        #expect(form.message == "What this login asks for has changed. Open the login to review the new sign-in.")
        #expect(!form.canFind(saving: false))
        #expect(!form.canSave(saving: false))
        #expect(server.requests.map(\.method) == ["POST"])
    }

    @Test func staleRecipeCannotBeResubmittedWhenReloadFails() async throws {
        let server = SetupStub()
        server.answer { _ in .init(200, Self.loginJSON(state: "waiting")) }
        let store = makeStore(server)
        await store.load()

        server.answer { request in
            if request.method == "GET" {
                return .init(409, #"{"error":{"code":"refused","message":"Store is unreadable."}}"#)
            }
            return .init(409, #"{"error":{"code":"changed","message":"Review the changed sign-in."}}"#)
        }
        let form = try makeLoginForm()
        form.username = "operator"
        form.password = "sample"
        #expect(await form.submit(to: store) == false)
        #expect(form.password.isEmpty)
        #expect(store.loadError == "Store is unreadable.")
        form.username = "operator"
        form.password = "retyped sample"
        #expect(!form.canSave(saving: false))
        #expect(await form.submit(to: store) == false)
        #expect(server.requests.map(\.method) == ["GET", "POST", "GET"])
    }

    @Test func olderServer404ShowsNewerServerMessage() async {
        let server = SetupStub()
        server.answer { _ in .init(404, #"{"error":{"code":"not_found","message":"Nothing at /app/v1/keys/wisp."}}"#) }
        let store = makeStore(server)

        await store.load()

        #expect(store.unsupported)
        #expect(store.loadError == "This needs a newer SHAFT server.")
        #expect(store.keys == nil)
    }

    @Test func valueIsClearedOnSuccessCancelAndClose() async throws {
        let server = SetupStub()
        server.answer { _ in .init(200, Self.sampleJSON) }
        let store = makeStore(server)

        let form = InstanceKeyForm()
        #expect(!form.canSave(saving: false))
        form.name = "github"
        form.value = "  ghp_secret_value_1  "
        form.hostsText = "https://api.github.com/x, uploads.github.com"
        #expect(form.canSave(saving: false))
        #expect(!form.canSave(saving: true))

        let saved = await form.submit(to: store)
        #expect(saved)
        #expect(form.value.isEmpty)
        #expect(store.outcome == .saved("github"))
        #expect(store.keys?.map(\.name) == ["drive", "github"])
        let request = try #require(server.requests.first)
        #expect((request.method, request.path) == ("POST", "/app/v1/keys/wisp"))
        #expect(request.json?["hosts"] as? [String] == ["https://api.github.com/x", "uploads.github.com"])
        #expect(request.json?["value"] as? String == "ghp_secret_value_1")
        #expect(request.json?["replace"] == nil)

        // Cancel clears value.
        let cancelled = InstanceKeyForm()
        cancelled.name = "linear"
        cancelled.value = "lin_secret"
        cancelled.cancel()
        #expect(cancelled.value.isEmpty)

        // Closing the form clears value.
        let closed = InstanceKeyForm()
        closed.value = "closed_secret"
        closed.clearSecret()
        #expect(closed.value.isEmpty)
    }

    @Test func existsConflictKeepsFieldsAndAllowsExplicitReplace() async throws {
        let server = SetupStub()
        server.answer { request in
            if request.json?["replace"] as? Bool == true {
                return .init(200, Self.sampleJSON)
            }
            return .init(409, #"{"error":{"code":"exists","message":"A key named github already exists."}}"#)
        }
        let store = makeStore(server)

        let form = InstanceKeyForm()
        form.name = "github"
        form.value = "ghp_new_secret"
        form.hostsText = "api.github.com"
        form.header = "X-Api-Key"
        form.scheme = ""

        let first = await form.submit(to: store)
        #expect(!first)
        #expect(form.existingConflict == "A key named github already exists.")
        #expect(form.error == nil)
        #expect(form.name == "github")
        #expect(form.value == "ghp_new_secret")
        #expect(form.hostsText == "api.github.com")
        #expect(form.header == "X-Api-Key")
        #expect(form.scheme == "")
        #expect(server.requests.count == 1)
        #expect(server.requests[0].json?["replace"] == nil)

        let second = await form.submit(to: store, replace: true)
        #expect(second)
        #expect(form.value.isEmpty)
        #expect(form.existingConflict == nil)
        #expect(server.requests.count == 2)
        #expect(server.requests[1].json?["replace"] as? Bool == true)
        #expect(server.requests[1].json?["header"] as? String == "X-Api-Key")
        #expect(server.requests[1].json?["scheme"] as? String == "")
    }

    @Test func editingNameClearsExistsConflict() async {
        let server = SetupStub()
        server.answer { _ in
            .init(409, #"{"error":{"code":"exists","message":"A key named github already exists."}}"#)
        }
        let store = makeStore(server)
        let form = InstanceKeyForm()
        form.name = "github"
        form.value = "tok"
        form.hostsText = "api.github.com"

        _ = await form.submit(to: store)
        #expect(form.existingConflict != nil)
        form.name = "github2"
        form.nameDidChange()
        #expect(form.existingConflict == nil)
    }

    @Test func replacePrefillsExistingMetadataAndSendsReplaceTrue() async throws {
        let server = SetupStub()
        server.answer { _ in .init(200, Self.sampleJSON) }
        let store = makeStore(server)
        let existing = InstanceKey(name: "github", kind: "key", hosts: ["api.github.com", "uploads.github.com"],
                                   header: "X-Token", scheme: "", address: nil, created: "2026-12-19T11:51:32")

        let form = InstanceKeyForm(replacing: existing)
        #expect(form.isReplacing)
        #expect(form.name == "github")
        #expect(form.value.isEmpty)
        #expect(form.hostsText == "api.github.com, uploads.github.com")
        #expect(form.header == "X-Token")
        #expect(form.scheme == "")
        #expect(form.hasCustomAdvanced)

        form.value = "replacement_secret"
        let ok = await form.submit(to: store)
        #expect(ok)
        #expect(form.value.isEmpty)
        let request = try #require(server.requests.first)
        #expect(request.json?["replace"] as? Bool == true)
        #expect(request.json?["header"] as? String == "X-Token")
        #expect(request.json?["scheme"] as? String == "")
    }

    @Test func failuresOnReloadSaveAndDeleteKeepTheExistingList() async {
        let server = SetupStub()
        server.answer { _ in .init(200, Self.sampleJSON) }
        let store = makeStore(server)

        await store.load()
        let initial = store.keys
        #expect(initial?.map(\.name) == ["drive", "github"])

        server.answer { _ in .init(409, #"{"error":{"code":"refused","message":"Store is unreadable."}}"#) }
        await store.load()
        #expect(store.keys == initial)
        #expect(store.loadError == "Store is unreadable.")

        let form = InstanceKeyForm()
        form.name = "drive"
        form.value = "secret-never-shown"
        form.hostsText = "docs.googleapis.com"
        let saved = await form.submit(to: store)
        #expect(!saved)
        #expect(store.keys == initial)
        #expect(form.error == "Store is unreadable.")
        #expect(!(form.error ?? "").contains("secret-never-shown"))

        let deleted = await store.delete(name: "github")
        #expect(!deleted)
        #expect(store.keys == initial)
        #expect(store.deleteError == "Store is unreadable.")
    }

    private nonisolated static func accountJSON(state: String = "used",
                                                username: String = "operator@example.com") -> String {
        """
        {"keys":[{"name":"sitter","kind":"account","hosts":["sitter.example"],
          "address":"\(username)","created":"2026-12-28T16:20:00","account":{"state":"\(state)"}}]}
        """
    }

    private func makeAccountForm(state: String = "used",
                                 username: String = "operator@example.com") throws -> InstanceAccountForm {
        let keys = try SHAFTJSON.decoder().decode(
            InstanceKeys.self, from: Data(Self.accountJSON(state: state, username: username).utf8)
        )
        return InstanceAccountForm(key: try #require(keys.keys.first))
    }

    @Test func accountFormRevealsCopiesAndClearsSecretsOnHideDisappearCancelAndLateReply() async throws {
        let secret = "Ex4mple-S1tter!9876"
        let server = SetupStub()
        server.answer { _ in
            .init(200, #"{"name":"sitter","username":"operator@example.com","password":"\#(secret)"}"#)
        }
        let store = makeStore(server)
        let form = try makeAccountForm()
        #expect(form.revealedPassword == nil)
        #expect(!form.canSave(saving: false))
        #expect(InstanceAccountForm.statusLine(for: "new") == "Not used on the site yet")
        #expect(InstanceAccountForm.statusLine(for: "used") == "Typed on the site, not confirmed yet")
        #expect(InstanceAccountForm.statusLine(for: "registered") == "Registered")

        // Reveal holds password only on the form; hide clears it.
        #expect(await form.reveal(from: store))
        #expect(form.revealedPassword == secret)
        #expect(store.keys == nil)
        form.hide()
        #expect(form.revealedPassword == nil)

        // Copy while hidden fetches on demand and never leaves the password revealed in the form.
        var copied: String?
        #expect(await form.copyPassword(from: store) { value in copied = value; return true })
        #expect(copied == secret)
        #expect(form.revealedPassword == nil)

        // Disappear (clearSecret) clears both revealedPassword and typed newPassword.
        #expect(await form.reveal(from: store))
        form.newPassword = "typed-replacement"
        form.clearSecret()
        #expect(form.revealedPassword == nil)
        #expect(form.newPassword.isEmpty)

        // Cancel clears secrets, username input and error.
        #expect(await form.reveal(from: store))
        form.username = "other@sitter.example"
        form.newPassword = "typed-replacement"
        form.cancel()
        #expect(form.revealedPassword == nil)
        #expect(form.newPassword.isEmpty)
        #expect(form.username.isEmpty)

        // Hiding while a reveal is in flight discards the late response.
        let gate = Gate()
        server.answer { _ in
            .init(200, #"{"name":"sitter","username":"operator@example.com","password":"\#(secret)"}"#,
                  hold: { await gate.wait() })
        }
        let pending = Task { await form.reveal(from: store) }
        while !form.revealing { await Task.yield() }
        form.hide()
        gate.open()
        #expect(await pending.value == false)
        #expect(form.revealedPassword == nil)
        #expect(!form.revealing)
    }

    @Test func accountFormBlankKeepsOmitsBlankFieldsAndRedactsErrors() async throws {
        let server = SetupStub()
        let store = makeStore(server)
        let form = try makeAccountForm(state: "used", username: "operator@example.com")

        // Both blank: cannot save and sends nothing.
        form.username = "   "
        form.newPassword = ""
        #expect(!form.canSave(saving: false))
        #expect(await form.submit(to: store) == false)
        #expect(server.requests.isEmpty)

        // Username only: omits password and transitions state to registered.
        server.answer { _ in .init(200, Self.accountJSON(state: "registered", username: "renamed@sitter.example")) }
        form.username = "  renamed@sitter.example  "
        #expect(form.canSave(saving: false))
        #expect(await form.submit(to: store))
        #expect(form.currentUsername == "renamed@sitter.example")
        #expect(form.state == "registered")
        #expect(form.username.isEmpty)
        #expect(form.revealedPassword == nil)
        let first = try #require(server.requests.last)
        #expect((first.method, first.path) == ("POST", "/app/v1/keys/wisp/account"))
        #expect(first.json as? [String: String] == ["name": "sitter", "username": "renamed@sitter.example"])

        // Password only: omits username, clears newPassword after save.
        let rotated = "R0tated-S1tter!4321"
        form.newPassword = rotated
        #expect(form.canSave(saving: false))
        #expect(await form.submit(to: store))
        #expect(form.newPassword.isEmpty)
        let second = try #require(server.requests.last)
        #expect(second.json as? [String: String] == ["name": "sitter", "password": rotated])

        // Error echoing submitted password is redacted.
        let typedSecret = "secret-never-shown-in-error"
        server.answer { _ in .init(400, #"{"error":{"code":"bad_request","message":"Invalid: \#(typedSecret)"}}"#) }
        form.newPassword = typedSecret
        #expect(await form.submit(to: store) == false)
        #expect(form.saveError == "Couldn't save the account.")
        #expect(form.saveError?.contains(typedSecret) == false)
    }

    @Test func accountStore404DistinguishesMissingRouteFromMissingAccount() async {
        let server = SetupStub()
        let store = makeStore(server)

        // Older server without the route ("Nothing at ..."): newerServerMessage.
        server.answer { _ in
            .init(404, #"{"error":{"code":"not_found","message":"Nothing at /app/v1/keys/wisp/reveal."}}"#)
        }
        #expect(await store.revealAccount(name: "sitter") == .failed(InstanceKeysStore.newerServerMessage))
        #expect(await store.changeAccount(name: "sitter", username: "a@sitter.example", password: nil)
                == .failed(InstanceKeysStore.newerServerMessage))

        // Non-JSON HTTP 404: newerServerMessage.
        server.answer { _ in .init(404, "Not Found") }
        #expect(await store.revealAccount(name: "sitter") == .failed(InstanceKeysStore.newerServerMessage))
        #expect(await store.changeAccount(name: "sitter", username: "a@sitter.example", password: nil)
                == .failed(InstanceKeysStore.newerServerMessage))

        // Current server with not_found and a real server message: keeps the server message.
        server.answer { _ in
            .init(404, #"{"error":{"code":"not_found","message":"No account named sitter."}}"#)
        }
        #expect(await store.revealAccount(name: "sitter") == .failed("No account named sitter."))
        #expect(await store.changeAccount(name: "sitter", username: "a@sitter.example", password: nil)
                == .failed("No account named sitter."))
    }

    @Test func loginWithAccountApprovesWithBlankFields() async throws {
        let payload = #"""
        {"keys":[{"name":"sitter-api","kind":"login","address":null,"login":{
          "state":"waiting","needs":[],"uses":["user name, as typed","password, as typed"],
          "digest":"original","hosts":["api.sitter.example"],"account":"sitter"
        }}]}
        """#
        let readyPayload = #"""
        {"keys":[{"name":"sitter-api","kind":"login","address":"operator@example.com","login":{
          "state":"ready","needs":[],"uses":["user name, as typed","password, as typed"],
          "digest":"original","hosts":["api.sitter.example"],"account":"sitter"
        }}]}
        """#
        let row = try #require(SHAFTJSON.decoder().decode(InstanceKeys.self, from: Data(payload.utf8)).keys.first)
        let form = InstanceLoginForm(key: row, login: try #require(row.login))
        #expect(form.usesAccount)
        #expect(!form.hasStoredPassword)
        #expect(form.canSave(saving: false))

        let server = SetupStub()
        server.answer { _ in .init(200, readyPayload) }
        let store = makeStore(server)
        #expect(await form.submit(to: store))
        let request = try #require(server.requests.first)
        #expect((request.method, request.path) == ("POST", "/app/v1/keys/wisp/login"))
        let sent = try #require(request.json)
        #expect(sent["account"] as? Bool == true)   // says the account was on screen: the server refuses an approval without it
        #expect(sent.filter { $0.key != "account" } as? [String: String] == [
            "name": "sitter-api", "username": "", "password": "", "digest": "original",
        ])
    }
}
