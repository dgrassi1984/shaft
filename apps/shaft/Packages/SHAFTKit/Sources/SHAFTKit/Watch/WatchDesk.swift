import Foundation

/// Handles a watch request using the paired app's server connection.
public enum WatchDesk {
    @MainActor
    public static func handle(
        _ request: WatchRequest, client: APIClient, language: (String) -> VoiceLanguage,
        manner: (_ instance: String, _ text: String) -> SpokenManner? = { _, _ in nil }, answer: (WatchAnswer) -> Void
    ) async -> WatchReplyPayload? {
        await handle(request, client: client, language: language, mailboxKeyID: nil, manner: manner, answer: answer)
    }

    @MainActor
    static func handle(
        _ request: WatchRequest, client: APIClient, language: (String) -> VoiceLanguage,
        mailboxKeyID: String?, manner: (_ instance: String, _ text: String) -> SpokenManner? = { _, _ in nil },
        answer: (WatchAnswer) -> Void
    ) async -> WatchReplyPayload? {
        switch request {
        case .receipt(let event):
            let watch = ReceiptEvent(instance: event.instance, target: event.target, state: event.state,
                                     at: event.at, source: .watch)
            switch await client.deliverReceipts(event.instance, events: [watch]) {
            case .remove: answer(WatchAnswer())
            case .retry: answer(.failed("The receipt could not be sent yet."))
            }
        case .instances:
            do {
                guard case .value(let list, _) = try await client.instances() else {
                    answer(.failed("The server sent no instance list."))
                    return nil
                }
                answer(WatchAnswer(instances: list.instances.map(\.name)))
            } catch {
                answer(.failed(WatchTurn.describe(error)))
            }
        case .send(let instance, let text, let mid):
            let sent: SendResponse
            do {
                sent = try await WatchTurn.send(text, mid: mid, to: instance, client: client, mailboxKeyID: mailboxKeyID,
                                                manner: manner(instance, text))
            } catch {
                answer(.failed(WatchTurn.describe(error)))
                return nil
            }
            answer(WatchAnswer(said: sent.said, chat: sent.chat))
            let fallback = language(instance)
            do {
                if let reply = try await WatchTurn.reply(to: mid, in: instance, chat: sent.chat,
                                                          client: client, fallback: fallback) {
                    return reply
                }
                guard mailboxKeyID != nil else { return nil }
                return failure("\(instance) wrote no reply.", instance: instance, mid: mid, language: fallback)
            } catch {
                guard mailboxKeyID != nil else { return nil }
                return failure(WatchTurn.describe(error), instance: instance, mid: mid, language: language(instance))
            }
        case .latestTurn(let instance, let mid, let chat):
            do {
                if mailboxKeyID != nil {
                    answer(WatchAnswer(reply: try await WatchTurn.reply(to: mid, in: instance, chat: chat,
                                                                        client: client, fallback: language(instance))))
                } else {
                    answer(try await WatchTurn.check(to: mid, in: instance, chat: chat,
                                                     client: client, fallback: language(instance)))
                }
            } catch {
                answer(.failed(WatchTurn.describe(error)))
            }
        case .latest(let instance):
            do {
                let reply = if mailboxKeyID == nil {
                    try await WatchTurn.latestWritten(instance, client: client, fallback: language(instance))
                } else {
                    try await WatchTurn.latest(instance, client: client, fallback: language(instance))
                }
                answer(WatchAnswer(reply: reply))
            } catch {
                answer(.failed(WatchTurn.describe(error)))
            }
        }
        return nil
    }

    private static func failure(_ message: String, instance: String, mid: String,
                                language: VoiceLanguage) -> WatchReplyPayload {
        WatchReplyPayload(instance: instance, mid: mid, text: "", spoken: [], language: language.bcp47,
                          voice: nil, failure: message)
    }
}
