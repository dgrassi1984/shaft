import Foundation
import Testing
@testable import SHAFTKit

@MainActor
struct TypedPreparationTests {
    let server = URL(string: "https://example.test")!
    let other = URL(string: "https://other.test")!

    @Test func focusAndFirstCharacterShareOneMinutePerConversation() {
        var time: TimeInterval = 0
        let policy = TypedPreparation { time }
        func ask(_ event: TypedPreparation.Event, _ ref: ChatRef = .from) -> Bool {
            policy.shouldAsk(event, server: server, instance: "example", ref: ref,
                             writable: true, replying: false, speaking: false)
        }
        #expect(!ask(.edit))
        #expect(ask(.focus))
        #expect(!ask(.firstCharacter))
        #expect(ask(.firstCharacter, .thread("a")))
        time = 59
        #expect(!ask(.edit))
        time = 60
        #expect(ask(.edit))
        #expect(!ask(.focus))
    }

    @Test func silentSkipsAndAMissingRouteAreScopedToTheInstance() {
        let policy = TypedPreparation()
        func ask(_ url: URL, _ instance: String = "example", ref: ChatRef = .from, writable: Bool = true,
                 replying: Bool = false, speaking: Bool = false) -> Bool {
            policy.shouldAsk(.focus, server: url, instance: instance, ref: ref,
                             writable: writable, replying: replying, speaking: speaking)
        }
        #expect(!ask(DemoServer.baseURL))
        #expect(!ask(server, ref: .earlier("a")))
        #expect(!ask(server, writable: false))
        #expect(!ask(server, replying: true))
        #expect(!ask(server, speaking: true))
        policy.failed(.http(status: 500, body: ""), server: server, instance: "example")
        #expect(ask(server))
        policy.failed(.http(status: 404, body: ""), server: server, instance: "example")
        #expect(!ask(server, ref: .thread("b")))
        #expect(ask(other))
        #expect(ask(server, "wisp"))           // one instance deleted does not end it for the others
    }
}
