import Foundation

/// The iPhone's half of a turn the Apple Watch asked for (WatchProtocol.swift): send what was dictated on the watch as
/// a voice message, follow the reply to its end, and hand back what the watch shows and speaks. No WatchConnectivity
/// here: the iOS app's `WatchRelay` carries the requests and answers; this is the part the tests drive.
public enum WatchTurn {
    /// How long the instance's voice may take to look up before the reply goes out with the system voice.
    static let voiceLookupTimeout: Duration = .seconds(2)

    /// Send `text` to `instance` as a voice message (`voice=1`, so the reply is written to be heard) in its current
    /// chat. Returns the server's confirmation; throws its refusal or the transport error.
    public static func send(_ text: String, mid: String, to instance: String,
                            client: APIClient) async throws -> SendResponse {
        try await send(text, mid: mid, to: instance, client: client, mailboxKeyID: nil)
    }

    static func send(_ text: String, mid: String, to instance: String, client: APIClient,
                     mailboxKeyID: String?, manner: SpokenManner? = nil) async throws -> SendResponse {
        var message = OutgoingMessage(mid: mid, text: text, mode: .now, voice: true)
        message.manner = manner
        message.surface = .watch
        return try await client.send(instance, message, mailboxKeyID: mailboxKeyID)
    }

    /// Follow only the reply associated with this send. A queued or late turn may have to wait for its own reply.
    public static func reply(to mid: String, in instance: String, chat: String?, client: APIClient,
                             fallback: VoiceLanguage) async throws -> WatchReplyPayload? {
        while true {
            switch try await look(to: mid, in: instance, chat: chat, client: client) {
            case .finished(let reply, let cid):
                return await payload(reply.content, failure: reply.failure?.detail, instance: instance, mid: mid,
                                     client: client, fallback: fallback, map: reply.maps.last,
                                     cid: cid, turn: reply)
            case .running(let id):
                if let id, let (text, aloud, failure, closes) = try await follow(instance, cid: chat, client: client,
                                                                                exactReply: id) {
                    // Map boxes are joined onto the saved assistant item, not carried by the stream.
                    if case .finished(let reply, let cid) = try? await look(to: mid, in: instance, chat: chat, client: client) {
                        return await payload(reply.content, failure: reply.failure?.detail ?? failure,
                                             instance: instance, mid: mid, client: client,
                                             fallback: fallback, map: reply.maps.last, cid: cid, turn: reply)
                    }
                    return await payload(text, failure: failure, instance: instance, mid: mid,
                                         client: client, fallback: fallback, map: nil, cid: nil, turn: nil, aloud: aloud,
                                         closes: closes)
                }
                try await Task.sleep(for: .milliseconds(500))
            case .nothing:
                return nil
            }
        }
    }

    private enum Look {
        case finished(AssistantItem, cid: String?)
        case running(String?)
        case nothing
    }

    /// One feed read, shared by the check and the long follow.
    private static func look(to mid: String, in instance: String, chat: String?, client: APIClient) async throws -> Look {
        let ref = chat == "from" ? ChatRef.from : chat.map(ChatRef.earlier) ?? .current
        guard case .value(let feed, _) = try await client.feed(instance, ref: ref, all: true, watch: false)
        else { return .nothing }
        let items = feed.content?.items ?? []
        let turn = items.compactMap { item -> UserItem? in
            guard case .user(let user) = item, user.mid == mid || user.watchMids?.contains(mid) == true
            else { return nil }
            return user
        }.first
        let replies = items.compactMap { item -> AssistantItem? in
            if case .assistant(let reply) = item { return reply }
            return nil
        }
        // Older feeds have only the user mid and turn order. A marked late interjection belongs after
        // the answer it missed. An unmarked interjection on an older server has no reliable association.
        // A later user turn can have its own reply even when this turn was answered only by a reaction.
        let byPosition = turn.flatMap { user in
            guard !user.interjected || user.after != nil else { return nil as AssistantItem? }
            let after = user.after ?? user.k
            guard let reply = replies.first(where: { $0.k > after }),
                  !items.contains(where: {
                      if case .user(let later) = $0 {
                          return !later.interjected && later.k > user.k && later.k < reply.k
                      }
                      return false
                  }) else { return nil }
            return reply
        }
        if let reply = replies.first(where: { $0.watchMids?.contains(mid) == true })
            ?? byPosition.flatMap({ $0.watchMids == nil ? $0 : nil }) {
            return .finished(reply, cid: feed.content?.chat?.id ?? chat)
        }
        if feed.reply?.watchMids?.contains(mid) == true {
            return .running(feed.reply?.streamId)
        }
        if feed.reply != nil, turn != nil || feed.content?.queued.contains(where: { $0.mid == mid }) == true {
            return .running(nil)
        }
        return .nothing
    }

    static func check(to mid: String, in instance: String, chat: String?, client: APIClient,
                      fallback: VoiceLanguage) async throws -> WatchAnswer {
        switch try await look(to: mid, in: instance, chat: chat, client: client) {
        case .finished(let reply, let cid):
            return WatchAnswer(reply: await payload(reply.content, failure: reply.failure?.detail,
                                                    instance: instance, mid: mid, client: client, fallback: fallback,
                                                    map: reply.maps.last, cid: cid, turn: reply))
        case .running: return WatchAnswer(running: true)
        case .nothing: return WatchAnswer()
        }
    }

    /// The reply still running in `instance`'s current chat, followed to its end; else the last message the instance
    /// wrote there. Nil when it has written nothing yet.
    public static func latest(_ instance: String, client: APIClient,
                              fallback: VoiceLanguage) async throws -> WatchReplyPayload? {
        if let (text, aloud, failure, _) = try await follow(instance, cid: nil, client: client) {
            if case .value(let feed, _) = try? await client.feed(instance, watch: false),
               let reply = lastWrittenItem(in: feed), reply.content == text {
                return await payload(text, failure: reply.failure?.detail ?? failure, instance: instance, mid: nil,
                                     client: client, fallback: fallback, map: reply.maps.last,
                                     cid: feed.content?.chat?.id, turn: reply)
            }
            if !text.isEmpty || failure != nil {
                return await payload(text, failure: failure, instance: instance, mid: nil, client: client,
                                     fallback: fallback, map: nil, cid: nil, turn: nil, aloud: aloud)
            }
        }
        return try await latestWritten(instance, client: client, fallback: fallback)
    }

    /// One feed read for the iPhone's immediate answer, even while a reply is running.
    static func latestWritten(_ instance: String, client: APIClient,
                              fallback: VoiceLanguage) async throws -> WatchReplyPayload? {
        guard case .value(let feed, _) = try await client.feed(instance, watch: false),
              let reply = lastWrittenItem(in: feed) else { return nil }
        return await payload(reply.content, failure: reply.failure?.detail, instance: instance, mid: nil, client: client,
                             fallback: fallback, map: reply.maps.last,
                             cid: feed.content?.chat?.id, turn: reply)
    }

    /// The last message the instance wrote in this feed: its newest reply with words or a map in it.
    static func lastWritten(in feed: Feed) -> String? {
        lastWrittenItem(in: feed)?.content
    }

    private static func lastWrittenItem(in feed: Feed) -> AssistantItem? {
        for item in (feed.content?.items ?? []).reversed() {
            if case .assistant(let reply) = item,
               !reply.content.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || !reply.maps.isEmpty {
                return reply
            }
        }
        return nil
    }

    /// The reply stream to its end: the answer's text and optional speech, and the end event's failure and goodbye.
    /// Nil when the stream carried no event (`409 not_replying`).
    private static func follow(_ instance: String, cid: String?,
                               client: APIClient, exactReply: String? = nil) async throws -> (String, String?, String?, Bool)? {
        var answer: ChatStreamEvent?
        var failure: String?
        var closes = false
        var events = 0
        // watch: false: the iPhone follows this reply for the watch; its push must still come (the notification the
        // watch mirrors is the fallback when the relay can't deliver).
        for try await event in client.followReply(instance, after: 0, reply: exactReply, cid: cid, watch: false,
                                                 reconnects: 3, delay: .milliseconds(500), exact: exactReply != nil) {
            events += 1
            switch event.type {
            case .answer: answer = event
            case .end: (failure, closes) = (event.failure, event.closesTalk == true)
            default: break
            }
        }
        guard events > 0 else { return nil }
        return (answer?.text ?? "", answer?.aloud, failure, closes)
    }

    /// The reply as the watch takes it: the language read from its words (else the instance's language in the app),
    /// the instance's voice for that language when it has one, and the sentences to speak.
    static func payload(_ text: String, failure: String?, instance: String, mid: String?, client: APIClient,
                        fallback: VoiceLanguage, map: ChatMap? = nil) async -> WatchReplyPayload {
        await payload(text, failure: failure, instance: instance, mid: mid, client: client, fallback: fallback,
                      map: map, cid: nil, turn: nil)
    }

    private static func payload(_ text: String, failure: String?, instance: String, mid: String?, client: APIClient,
                                fallback: VoiceLanguage, map: ChatMap?, cid: String?,
                                turn: AssistantItem?, aloud: String? = nil,
                                closes: Bool = false) async -> WatchReplyPayload {
        let language = ReadAloudLanguage.detect(text) ?? fallback
        var chunker = SpeechChunker(language: language)
        var prefix = SpokenDeliveryPrefix()
        let speech = turn?.aloud ?? aloud
        let spoken = chunker.feed(prefix.feed(speech ?? text, final: true)) + chunker.finish()
        let voice = await voiceIdentifier(for: instance, language: language, client: client)
        let speed = client.cachedSpeed(instance)          // the lookup above refreshed it, else the last one saved
        var reply = WatchReplyPayload(instance: instance, mid: mid, text: text, spoken: spoken,
                                      language: language.bcp47, voice: voice,
                                      speed: speed == VoiceSpeed.normal ? nil : speed, failure: failure)
        reply.silent = speech?.isEmpty == true
        reply.closesTalk = failure == nil && turn?.closesTalk ?? closes
        reply.map = map.flatMap(WatchMapPayload.init)
        if let cid, let turn {
            reply.cid = cid
            reply.k = turn.k
            reply.isRead = turn.receipt != nil
        }
        return reply
    }

    /// The instance's voice for `language` (§17), or nil when it has none, the lookup fails or takes too long: the
    /// watch then speaks with its system voice for the language.
    static func voiceIdentifier(for instance: String, language: VoiceLanguage, client: APIClient) async -> String? {
        await withTaskGroup(of: String?.self) { group in
            group.addTask {
                let voices = try? await client.voices(instance)
                return (voices?.voices[language.rawValue] ?? nil)?.identifier
            }
            group.addTask {
                try? await Task.sleep(for: voiceLookupTimeout)
                return nil
            }
            let first = await group.next() ?? nil
            group.cancelAll()
            return first
        }
    }

    /// An error in words for the watch's small screen.
    public static func describe(_ error: any Error) -> String {
        (error as? LocalizedError)?.errorDescription ?? error.localizedDescription
    }
}

extension WatchMapPayload {
    init?(_ map: ChatMap) {
        guard let url = MapLinks.apple(map, road: map.road, stops: Set(map.stops.indices)) else { return nil }
        let path = map.selectedRoad(map.road)?.points.map(Polyline.decode) ?? []
        let points = path.count <= 100 ? path : (0..<100).map { path[$0 * (path.count - 1) / 99] }
        let stops = map.stops.map { stop in
            let details = [map.isExpired ? nil : stop.place.address, map.stopDetails(stop), stop.note]
                .compactMap { $0 }.filter { !$0.isEmpty }
            return Stop(name: stop.place.name, coordinate: map.isExpired ? nil : stop.place.coordinate,
                        line: details.joined(separator: " · "))
        }
        self.init(title: map.title, points: points, stops: stops, url: url.absoluteString)
    }
}
