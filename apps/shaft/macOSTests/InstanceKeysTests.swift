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
                                             host: String = "api.petshop.example") -> String {
        let address = state == "waiting" ? "null" : #""operator""#
        let problem = state == "failed" ? #""The service refused the sign-in.""# : "null"
        return """
        {"keys":[{"name":"petshop","kind":"login","address":\(address),"login":{
          "state":"\(state)","needs":["username","password"],"uses":["user name, as typed","password, MD5"],
          "digest":"\(digest)","hosts":["\(host)"],"problem":\(problem)
        }}]}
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

        form.password = "sample"
        form.cancel()
        #expect(form.password.isEmpty)
        form.password = "sample"
        form.clearSecret()
        #expect(form.password.isEmpty)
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
}
