import SHAFTKit
import Testing

struct ContactsTests {
    @MainActor
    @Test func documentShareRequiresTheBytesShownInTheReview() async throws {
        let server = SetupStub()
        server.answer { _ in
            .init(200, #"{"path":"plan.md","text":"Caf\u00e9","sha":"current-sha","in_chat":false,"threads":[]}"#)
        }
        let store = ContactsStore(client: APIClient(credential: server.credential, session: server.session))
        let match = try await store.reviewedVersion(instance: "example", path: "plan.md", shown: "Caf\u{e9}")
        let changed = try await store.reviewedVersion(instance: "example", path: "plan.md", shown: "Cafe\u{301}")
        #expect(match?.sha == "current-sha")
        #expect(changed == nil)
    }

    @MainActor
    @Test func rebuiltPaneLoadsWhilePreviousReadIsCancelled() async {
        let server = SetupStub()
        let firstStarted = Gate()
        let firstReply = Gate()
        let secondStarted = Gate()
        let secondReply = Gate()
        let requests = Probes()
        let body = #"{"ready":true,"setting_up":false,"can_invite":false,"stopped":false,"contacts":[]}"#
        server.answer { _ in
            requests.add()
            if requests.count == 1 {
                return .init(200, body, hold: {
                    firstStarted.open()
                    await firstReply.wait()
                })
            }
            return .init(200, body, hold: {
                secondStarted.open()
                await secondReply.wait()
            })
        }
        let store = ContactsStore(client: APIClient(credential: server.credential, session: server.session))
        let original = Task { await store.refresh() }
        await firstStarted.wait()
        #expect(store.refreshing)

        let cancelOriginal = Task {
            await secondStarted.wait()
            original.cancel()
            firstReply.open()
            secondReply.open()
        }
        await store.refresh()
        secondStarted.open() // Release the canceller if the rebuilt pane skipped its read.
        await cancelOriginal.value
        await original.value

        #expect(server.requests.map(\.path) == ["/app/v1/contacts", "/app/v1/contacts"])
        #expect(store.response?.ready == true)
        #expect(store.loadError == nil)
        #expect(!store.refreshing)
    }

    @Test func newestInvitationWaitsAndReplacesTheOpenLink() throws {
        let first = try #require(ContactInvitationLink("shaft://invite#first"))
        let second = try #require(ContactInvitationLink("shaft://invite#second"))
        let third = try #require(ContactInvitationLink("shaft://invite#third"))
        var presentation = ContactInvitationPresentation()
        var shownNow = false   // #expect cannot call a mutating method

        shownNow = presentation.receive(first, hostAvailable: false)
        #expect(!shownNow)
        shownNow = presentation.receive(second, hostAvailable: false)
        #expect(!shownNow)
        #expect(presentation.item == nil)
        shownNow = presentation.receive(second, hostAvailable: true)
        #expect(shownNow)
        let shown = try #require(presentation.item)
        #expect(shown.link == second)

        shownNow = presentation.receive(third, hostAvailable: false)
        #expect(shownNow)
        presentation.dismiss(shown.id, link: second)
        #expect(presentation.item?.id == shown.id)
        #expect(presentation.item?.link == third)
        presentation.dismiss(shown.id, link: third)
        #expect(presentation.item == nil)
    }
}
