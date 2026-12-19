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

    private func makeStore(_ server: SetupStub, instance: String = "wisp") -> InstanceKeysStore {
        let client = APIClient(credential: server.credential, session: server.session)
        return InstanceKeysStore(client: client, instance: instance)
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
