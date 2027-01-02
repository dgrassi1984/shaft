import Foundation
import Synchronization
import Testing
@testable import SHAFTKit

@MainActor
struct DemoTests {
    private func session(replyNow: @escaping @Sendable () -> Date = { Date() }) throws -> (SHAFTSession, URL) {
        let root = FileManager.default.temporaryDirectory.appending(path: "shaft-demo-test-\(UUID().uuidString)")
        let session = SHAFTSession(pairing: PairingStore(store: MemoryCredentialStore()),
                                   outbox: try Outbox(directory: root.appending(path: "outbox")),
                                   drafts: DraftStore(directory: root.appending(path: "drafts")))
        session.startDemo(replyNow: replyNow)
        return (session, root)
    }

    private func feed(_ client: APIClient, _ name: String, cid: String? = nil) async throws -> Feed {
        guard case .value(let feed, _) = try await client.feed(name, cid: cid) else {
            throw APIError.decoding(path: "demo", message: "Expected a full feed")
        }
        return feed
    }

    @Test func demoWorkBadgeCountsOnlyItemsInstancesWaitOn() async throws {
        let (session, root) = try session()
        defer { session.leaveDemo(); try? FileManager.default.removeItem(at: root) }
        let client = try #require(session.store?.client)
        guard case .value(let waiting, _) = try await client.waiting(),
              case .value(let sidebar, _) = try await client.instances() else {
            Issue.record("Expected waiting items and sidebar counts")
            return
        }
        #expect(waiting.items.contains { $0.knownKind == .meeting })
        let counted = waiting.items.filter(\.instanceWaits)
        let byInstance = Dictionary(grouping: counted.compactMap(\.instance), by: { $0 }).mapValues(\.count)
        #expect(waiting.count == counted.count)
        #expect(waiting.byInstance == byInstance)
        #expect(sidebar.waiting == WaitingCounts(count: counted.count, byInstance: byInstance))
    }

    @Test func demoArchiveGrantsAndMovePreviewFollowSavedChanges() async throws {
        let (session, root) = try session()
        defer { session.leaveDemo(); try? FileManager.default.removeItem(at: root) }
        let client = try #require(session.store?.client)
        let listing = try await client.archive()
        let document = try #require(listing.documents.first)
        let waiting = try #require(document.waiting.first)
        #expect(try await client.archiveWaiting(document.id, waiting: waiting.id).by == "wisp")
        let section = try await client.saveArchiveSection(title: "Example")
        let preview = try await client.archiveMovePreview(document.id, section: section.id)
        let granted = try await client.grantAccess("wisp", .archive(section: section.id, level: .propose))
        #expect(granted.archive?.sections.first { $0.id == section.id }?.level == .propose)
        let fresh = try #require(try await client.confirmArchiveMove(document.id, preview: preview))
        #expect(fresh.gains.map(\.instance) == ["wisp"])
        #expect(fresh.keepsFile == document.instance)
        #expect(try await client.confirmArchiveMove(document.id, preview: fresh) == nil)
        #expect(try await client.archiveDoc(document.id).document.section == section.id)
    }

    @Test func demoAskFirstRoundTripIsPerInstance() async throws {
        let (session, root) = try session()
        defer { session.leaveDemo(); try? FileManager.default.removeItem(at: root) }
        let client = try #require(session.store?.client)
        let off = AccessResponse.AskFirst(on: false, overreach: false)
        let on = AccessResponse.AskFirst(on: true, overreach: false)
        #expect(try await client.access("tundra").askFirst == off)
        let granted = try await client.grantAccess("tundra", AccessGrant(grant: "ask_first", action: "grant"))
        #expect(granted.askFirst == on)
        #expect(try await client.access("tundra").askFirst == on)
        #expect(try await client.access("wisp").askFirst == off)
        let revoked = try await client.grantAccess("tundra", AccessGrant(grant: "ask_first", action: "revoke"))
        #expect(revoked.askFirst == off)
        #expect(try await client.access("tundra").askFirst == off)
    }

    @Test func demoAllowanceCanBeStoppedAndRetainsHistory() async throws {
        let (session, root) = try session()
        defer { session.leaveDemo(); try? FileManager.default.removeItem(at: root) }
        let client = try #require(session.store?.client)
        let access = try await client.access("tundra")
        let allowances = try #require(access.allowances)
        let active = try #require(allowances.active.first)
        #expect(allowances.log.first?.id == active.id)
        #expect(allowances.log.first?.allowed == true)
        #expect(try await client.access("wisp").allowances?.active.isEmpty == true)

        let stop = AccessGrant(grant: "allowance", action: "revoke", what: active.id)
        let stopped = try await client.grantAccess("tundra", stop)
        #expect(stopped.allowances?.active.isEmpty == true)
        #expect(stopped.allowances?.log == allowances.log)
        #expect(try await client.access("tundra").allowances == stopped.allowances)
        do {
            _ = try await client.grantAccess("tundra", stop)
            Issue.record("Expected a second stop to be refused")
        } catch let error as APIError {
            #expect(error.status == 409)
        }
    }

    @Test func demoPicksModelsAndReopensArchivedThreads() async throws {
        let (session, root) = try session()
        defer { session.leaveDemo(); try? FileManager.default.removeItem(at: root) }
        let client = try #require(session.store?.client)
        let cid = "tundra-chat"
        let menu = try await client.chatModels("tundra")
        let choice = try #require(menu.choices.first)
        _ = try await client.setChatModel("tundra", cid: cid, model: choice.model, effort: "high", once: false)
        _ = try await client.setChatModel("tundra", cid: cid, model: choice.model, effort: "", once: true)
        let picked = try await feed(client, "tundra", cid: cid)
        #expect(picked.content?.chat?.model?.effort == "high")
        #expect(picked.content?.chat?.modelOnce?.once == true)
        _ = try await client.setChatModel("tundra", cid: cid, model: "", effort: "", once: true)
        let cleared = try await feed(client, "tundra", cid: cid)
        #expect(cleared.content?.chat?.model?.effort == "high")
        #expect(cleared.content?.chat?.modelOnce == nil)
        _ = try await client.end("tundra", cid: cid)
        #expect(try await client.threads("tundra").threads.isEmpty)
        #expect(try await client.chats("tundra").chats.map(\.id) == [cid])
        #expect(try await feed(client, "tundra", cid: cid).content?.canReopen == true)
        _ = try await client.reopen("tundra", cid: cid)
        #expect(try await client.threads("tundra").threads.map(\.id) == [cid])
        #expect(try await client.chats("tundra").chats.isEmpty)
        let reopened = try await feed(client, "tundra", cid: cid)
        #expect(reopened.content?.canReopen == false)
        #expect(reopened.content?.items == cleared.content?.items)
    }

    @Test func demoCoworkReturnsOneEmptyThreadForToday() async throws {
        let (session, root) = try session()
        defer { session.leaveDemo(); try? FileManager.default.removeItem(at: root) }
        let client = try #require(session.store?.client)
        let before = CoworkToday(enabled: true)
        let first = try await client.coworkThread(instance: "wisp")
        let second = try await client.coworkThread(instance: "wisp")
        #expect(first.id == second.id)
        #expect(first.title.hasPrefix("Co-work "))
        let list = try await client.threads("wisp")
        let thread = try #require(list.threads.first { $0.id == first.id })
        let after = CoworkToday(enabled: true)
        #expect((before.thread(in: list) ?? after.thread(in: list))?.id == first.id)
        #expect(list.threads.filter { $0.cowork != nil }.count == 1)
        #expect(thread.empty == true)
        #expect(!thread.unread)
        let opened = try await feed(client, "wisp", cid: first.id)
        #expect(opened.content?.items.isEmpty == true)
        _ = try await client.end("wisp", cid: first.id, ifEmpty: true)
        #expect(try await client.chats("wisp").chats.allSatisfy { $0.id != first.id })
    }

    @Test func demoForksFromMain() async throws {
        let (session, root) = try session()
        defer { session.leaveDemo(); try? FileManager.default.removeItem(at: root) }
        let client = try #require(session.store?.client)
        let main = try await feed(client, "wisp", cid: "from")
        let item = try #require(main.content?.items.first)
        guard case .sent(let message) = item else { Issue.record("Expected a message from a cycle"); return }
        let made = try await client.newThread("wisp", fork: ThreadFork(cid: "from", key: message.key))
        let created = try await feed(client, "wisp", cid: made.chat.id)
        #expect(created.content?.chat?.forked == ForkedFrom(cid: "from", title: "wisp", key: message.key,
                                                             by: "instance", text: message.text))
    }

    @Test func demoCalendarKeepsThreadMuteAndProposalDecisions() async throws {
        let (session, root) = try session()
        defer { session.leaveDemo(); try? FileManager.default.removeItem(at: root) }
        let client = try #require(session.store?.client)
        let listing = try await client.calendar(instance: "wisp")
        #expect(listing.accounts == 1 && listing.events.contains(where: \.allDay))
        let event = try #require(listing.events.first { $0.recurring })
        let proposal = try #require(listing.proposals.first)
        let thread = try await client.calendarThread(instance: "wisp", account: event.account, calendarID: event.calendarId,
                                                     eventID: event.eventId, prepare: true)
        #expect(thread.opened && thread.prepared)
        let reopened = try await client.calendarThread(instance: "wisp", account: event.account, calendarID: event.calendarId,
                                                       eventID: event.eventId, prepare: false)
        #expect(reopened.threadId == thread.threadId && !reopened.opened)
        _ = try await client.calendarMute(instance: "wisp", account: event.account, calendarID: event.calendarId,
                                          eventID: event.eventId, muted: true)
        #expect(try await client.approval(proposal.id, .decline).state == .declined)
        let refreshed = try await client.calendar(instance: "wisp")
        #expect(refreshed.events.first(where: \.recurring)?.threadId == thread.threadId)
        #expect(refreshed.events.first(where: \.recurring)?.muted == true)
        #expect(refreshed.proposals.isEmpty)
    }

    @Test func demoDocumentFavoritesAreListedAfterEachToggle() async throws {
        let (session, root) = try session()
        defer { session.leaveDemo(); try? FileManager.default.removeItem(at: root) }
        let client = try #require(session.store?.client)
        let list = try await client.docs("tundra")
        let doc = try #require(list.docs.first)
        #expect(doc.favoriteSupported && !doc.favorite)
        let answer = try await client.setDocFavorite("tundra", path: doc.path, favorite: true)
        #expect(answer.path == doc.path && answer.favorite)
        #expect(try await client.docs("tundra").docs.first?.favorite == true)
        #expect(try await client.docs("ada").docs.first?.favorite == false)
        #expect(try await client.setDocFavorite("tundra", path: doc.path, favorite: false).favorite == false)
        #expect(try await client.docs("tundra").docs.first?.favorite == false)
    }

    @Test func demoDocumentPinsJoinTheArtifactInTheSidebarAndAreNotFavorites() async throws {
        let (session, root) = try session()
        defer { session.leaveDemo(); try? FileManager.default.removeItem(at: root) }
        let client = try #require(session.store?.client)
        let doc = try #require(try await client.docs("ada").docs.first)
        #expect(try await client.setPin("tundra", slug: "build-times", pinned: true).shown.map(\.kind) == [.artifact])
        let answer = try await client.setDocPin("ada", path: doc.path, pinned: true)
        #expect(answer.shown.map(\.id) == ["ada/doc:\(doc.path)", "tundra/build-times"])
        #expect(answer.pins.map(\.slug) == ["build-times"])
        #expect(try await client.docs("ada").docs.first?.favorite == false)
        await #expect(throws: (any Error).self) { try await client.setDocPin("ada", path: "nope.md", pinned: true) }
        #expect(try await client.setDocPin("ada", path: doc.path, pinned: false).shown.map(\.id) == ["tundra/build-times"])
    }

    @Test func demoRenameUpdatesTheListPageAndPin() async throws {
        let (session, root) = try session()
        defer { session.leaveDemo(); try? FileManager.default.removeItem(at: root) }
        let instances = try #require(session.store)
        let store = ArtifactsStore(client: instances.client, instance: "tundra")
        let second = ArtifactsStore(client: instances.client, instance: "tundra")
        instances.trackArtifactTitles(in: second)
        await store.refresh()
        let entry = try #require(store.list?.artifacts.first)
        await store.load(entry.slug)
        await second.load(entry.slug)
        #expect(store.list?.canRename == true)
        #expect(await instances.setPin("tundra", slug: entry.slug, title: entry.title, version: entry.version, pinned: true))

        #expect(await store.rename(entry.slug, title: "  Build history  ", updating: instances))
        #expect(store.list?.artifacts.first?.title == "Build history")
        #expect(store.open?.title == "Build history")
        #expect(second.open?.title == "Build history")
        #expect(instances.pins.first { $0.slug == entry.slug }?.title == "Build history")
        #expect(try await instances.client.artifacts("tundra").artifacts.first?.title == "Build history")

        #expect(await store.rename(entry.slug, title: "", updating: instances))
        #expect(store.open?.title == entry.title)
        #expect(instances.pins.first { $0.slug == entry.slug }?.title == entry.title)
    }

    @Test func demoDocumentRenameUpdatesTheListPageAndPin() async throws {
        let (session, root) = try session()
        defer { session.leaveDemo(); try? FileManager.default.removeItem(at: root) }
        let instances = try #require(session.store)
        let store = DocumentsStore(client: instances.client, instance: "ada")
        let second = store.sibling()
        instances.trackDocumentTitles(in: second)
        await store.refresh()
        let entry = try #require(store.list?.docs.first)
        await store.load(entry.path)
        await second.refresh()
        await second.load(entry.path)
        #expect(store.list?.canRename == true)
        #expect(await instances.setDocPin("ada", path: entry.path, pinned: true))

        #expect(await store.rename(entry.path, title: "  Field   report  ", updating: instances))
        #expect(store.list?.docs.first?.title == "Field report")
        #expect(store.open?.title == "Field report")
        #expect(second.list?.docs.first?.title == "Field report")
        #expect(second.open?.title == "Field report")
        #expect(instances.pins.first { $0.path == entry.path }?.title == "Field report")
        #expect(try await instances.client.docs("ada").docs.first?.title == "Field report")
        #expect(try await instances.client.doc("ada", path: entry.path).title == "Field report")
        #expect(store.open?.sha == entry.sha)
        #expect(try await instances.client.docs("ada").docs.first?.mtime == entry.mtime)
        #expect(!(await store.rename(entry.path, title: "Invalid\nname", updating: instances)))
        #expect(store.open?.title == "Field report")

        #expect(await store.rename(entry.path, title: "", updating: instances))
        #expect(store.open?.title == entry.title)
        #expect(instances.pins.first { $0.path == entry.path }?.title == entry.title)
    }

    @Test func demoDeletionRemovesTheArtifactAndItsPinUntilTheNextRun() async throws {
        let (session, root) = try session()
        defer { session.leaveDemo(); try? FileManager.default.removeItem(at: root) }
        let client = try #require(session.store?.client)
        let list = try await client.artifacts("tundra")
        #expect(list.canDelete)
        let artifact = try #require(list.artifacts.first)
        #expect(try await client.setPin("tundra", slug: artifact.slug, pinned: true).pins.map(\.slug) == [artifact.slug])

        let answer = try await client.deleteArtifact("tundra", slug: artifact.slug)
        #expect(!answer.said.isEmpty)
        #expect(answer.pins.isEmpty)
        #expect(try await client.artifacts("tundra").artifacts.isEmpty)
        guard case .value(let instances, _) = try await client.instances() else {
            Issue.record("Expected an instances list")
            return
        }
        #expect(instances.pins?.isEmpty == true)
        do {
            _ = try await client.artifactPage("tundra", slug: artifact.slug)
            Issue.record("Expected the deleted page to be missing")
        } catch let error as APIError {
            #expect(error.status == 404)
            #expect(error.code == "not_found")
        }
        do {
            _ = try await client.deleteArtifact("tundra", slug: artifact.slug)
            Issue.record("Expected repeated deletion to return not_found")
        } catch let error as APIError {
            #expect(error.status == 404)
            #expect(error.code == "not_found")
        }
        session.leaveDemo()
        session.startDemo()
        let restarted = try #require(session.store?.client)
        #expect(try await restarted.artifacts("tundra").artifacts.map(\.slug) == [artifact.slug])
    }

    @Test func DemoOpensWithoutSavingPairingAndLeavesNoFiles() async throws {
        let (session, root) = try session()
        defer { session.leaveDemo(); try? FileManager.default.removeItem(at: root) }
        #expect(session.isDemo)
        #expect(session.isPaired)
        #expect(session.credential == ServerCredential(baseURL: URL(string: "https://demo.shaft.invalid")!,
                                                       device: "demo", secret: "demo", name: "demo", login: "demo"))
        #expect(try session.pairing.current() == nil)
        let directory = try #require(session.demoDirectory)
        let store = try #require(session.store)
        #expect(store.outbox.directory.path.hasPrefix(directory.path + "/"))
        #expect(store.drafts.directory.path.hasPrefix(directory.path + "/"))
        try store.drafts.save(Draft(text: "A throwaway draft"), for: "tundra")
        try store.outbox.enqueue(OutgoingMessage(text: "A throwaway message"), to: "tundra")
        await session.registerPush(token: Data([1, 2, 3]))
        #expect(session.pushStatus == "Not used in the demo")
        let relaunched = SHAFTSession(pairing: session.pairing,
                                      outbox: try Outbox(directory: root.appending(path: "outbox")),
                                      drafts: DraftStore(directory: root.appending(path: "drafts")))
        #expect(!relaunched.isPaired)
        session.leaveDemo()
        #expect(!session.isDemo)
        #expect(session.store == nil)
        #expect(session.credential == nil)
        #expect(session.demoDirectory == nil)
        #expect(session.problem == nil)
        #expect(session.loss == nil)
        #expect(!FileManager.default.fileExists(atPath: directory.path))
        #expect(try session.pairing.current() == nil)
    }

    @Test func DemoEveryCannedJSONBodyDecodes() async throws {
        let clock = DemoReplyClock()
        let (session, root) = try session(replyNow: { clock.now })
        defer { session.leaveDemo(); try? FileManager.default.removeItem(at: root) }
        let client = try #require(session.store?.client)
        func decode<T: Decodable>(_ type: T.Type, _ path: String, method: String = "GET",
                                   json: String? = nil) async throws -> T {
            var request = URLRequest(url: URL(string: "https://demo.shaft.invalid/app/v1/" + path)!)
            request.httpMethod = method
            request.httpBody = json.map { Data($0.utf8) }
            let (data, response) = try await client.session.data(for: request)
            #expect((response as? HTTPURLResponse)?.statusCode == 200)
            return try SHAFTJSON.decoder().decode(type, from: data)
        }
        _ = try await decode(ServerVersion.self, "version")
        let changelog = try await decode(ChangelogResponse.self, "changelog")
        #expect(changelog.releases.count == 1 && changelog.releases[0].running)
        let instances = try await decode(InstancesResponse.self, "instances")
        #expect(instances.instances.map(\.name) == ["tundra", "wisp", "ada"])
        #expect(instances.badge > 0)
        let heartbeat = try await decode(HeartbeatResponse.self, "heartbeat")
        #expect(heartbeat.instances.map(\.name) == instances.instances.map(\.name))
        #expect(heartbeat.instances.allSatisfy { $0.hourly.count == 24 && $0.windows.map(\.hours) == [1, 24, 168] })
        for name in ["tundra", "wisp", "ada"] {
            let threads = try await decode(ThreadsResponse.self, "threads/\(name)")
            #expect(!threads.threads.isEmpty)
            _ = try await decode(ChatsResponse.self, "chats/\(name)")
            _ = try await decode(PendingNotesResponse.self, "notes/\(name)")
            _ = try await decode(Feed.self, "chat/\(name)")
            _ = try await decode(Feed.self, "from/\(name)")
            for thread in threads.threads {
                let feed = try await decode(Feed.self, "chat/\(name)/\(thread.id)")
                #expect(feed.content?.chat?.title == thread.title)
            }
            _ = try await decode(DocsList.self, "docs/\(name)")
            _ = try await decode(CyclePlan.self, "plan/\(name)")
            let days = try await decode(CycleDaysResponse.self, "cycles/\(name)")
            #expect(days.days.first?.rows.count == 3)
            for row in days.days.flatMap(\.rows) {
                _ = try await decode(CycleDetail.self, "cycles/\(name)/\(row.id)")
            }
            _ = try await decode(VoicesResponse.self, "voices/\(name)")
            _ = try await decode(VoicesResponse.self, "voices/\(name)", method: "POST",
                                 json: #"{"language":"en","identifier":"demo-device-voice"}"#)
            _ = try await decode(VoicesResponse.self, "voices/\(name)", method: "POST",
                                 json: #"{"language":"en","clear":true}"#)
            _ = try await decode(SeenResponse.self, "chat/\(name)/seen", method: "POST")
            _ = try await decode(OkResponse.self, "chat/\(name)/away", method: "POST")
        }
        let doc = try await decode(DocumentDetail.self, "docs/ada/doc?path=field-notes.md")
        #expect(doc.text.contains("# Field notes"))
        _ = try await decode(PushStatus.self, "push/status")
        struct Report: Decodable { let available: [String: [VoicesResponse.AvailableVoice]] }
        _ = try await decode(Report.self, "voices/report", method: "POST", json: #"{"platform":"ios","voices":[]}"#)
        let created = try await decode(NewThreadResponse.self, "chat/ada/new", method: "POST", json: #"{"title":"A new idea"}"#)
        _ = try await decode(SaidResponse.self, "chat/ada/rename", method: "POST",
                             json: "{\"cid\":\"\(created.chat.id)\",\"title\":\"A small experiment\"}")
        let sent = try await client.send("tundra", OutgoingMessage(text: "Hello from the demo test"))
        #expect(sent.said == "sent")
        // Decode every event body supplied by the stream using the actual SSE client.
        var kinds: [ChatStreamEvent.Kind] = []
        clock.advance()
        for try await event in client.replyStream("tundra", cid: sent.chat) { kinds.append(event.type) }
        #expect(kinds == [.status, .draft, .stepEnd, .answer, .end])
        let answer = try await client.answer("wisp", ChoiceAnswerRequest(cid: "wisp-chat", file: "demo-question.md", picked: [0], other: nil))
        #expect(answer.answer.picked == [0])
        for route in ["unknown", "chat/unknown/stream"] {
            let (data, response) = try await client.session.data(from: URL(string: "https://demo.shaft.invalid/app/v1/" + route)!)
            #expect((response as? HTTPURLResponse)?.statusCode == 404)
            #expect(try SHAFTJSON.decoder().decode(ErrorBody.self, from: data).error.message == "Not available in the demo.")
        }
        let raw = try await client.rawDoc("ada", path: "field-notes.md")
        #expect(String(decoding: raw.data, as: UTF8.self) == DemoData.document)

    }

    @Test func demoPinnedCardCanBeClosedAndReopened() async throws {
        let (session, root) = try session()
        defer { session.leaveDemo(); try? FileManager.default.removeItem(at: root) }
        let client = try #require(session.store?.client)
        let initial = try await feed(client, "wisp", cid: "wisp-chat")
        let cards = try #require(initial.content?.cards)
        #expect(cards.count == 1)
        let card = try #require(cards.first)
        #expect(card.state == "active")
        #expect(card.body.split(separator: "\n").filter { $0.hasPrefix("|") }.count == 5)

        let closed = try await client.setCardClosed("wisp", cid: "wisp-chat", id: card.id, closed: true)
        #expect(closed.state == "closed")
        #expect(closed.closedBy == "operator")
        #expect(closed.rev == card.rev + 1)
        #expect(try await feed(client, "wisp", cid: "wisp-chat").content?.cards == [closed])

        let reopened = try await client.setCardClosed("wisp", cid: "wisp-chat", id: card.id, closed: false)
        #expect(reopened.state == "active")
        #expect(reopened.closedBy == nil)
        #expect(reopened.closedAt == nil)
        #expect(reopened.rev == closed.rev + 1)
        #expect(try await feed(client, "wisp", cid: "wisp-chat").content?.cards == [reopened])
    }

    @Test func DemoSendAppendsOperatorThenCannedReplyAndDeduplicates() async throws {
        let clock = DemoReplyClock()
        let (session, root) = try session(replyNow: { clock.now })
        defer { session.leaveDemo(); try? FileManager.default.removeItem(at: root) }
        let client = try #require(session.store?.client)
        let message = OutgoingMessage(text: "A message with a line break\nand a second line.", cid: "tundra-chat")
        let sent = try await client.send("tundra", message)
        #expect(try await client.send("tundra", message) == sent)
        let running = try await feed(client, "tundra")
        #expect(running.reply != nil)
        #expect(running.content?.items.count == 5)
        guard case .user(let user) = running.content?.items.last else { Issue.record("Missing operator message"); return }
        #expect(user.text == message.text)
        #expect(user.mid == message.mid)
        clock.advance()
        let done = try await feed(client, "tundra")
        #expect(done.reply == nil)
        #expect(done.content?.items.count == 6)
        #expect(WatchTurn.lastWritten(in: done) == DemoData.reply)
    }

    @Test func DemoSendFromTheDefaultConversationKeepsItsFeedShape() async throws {
        let clock = DemoReplyClock()
        let (session, root) = try session(replyNow: { clock.now })
        defer { session.leaveDemo(); try? FileManager.default.removeItem(at: root) }
        let client = try #require(session.store?.client)
        let sent = try await client.send("tundra", OutgoingMessage(text: "Hello from Main", cid: "from"))
        #expect(sent.chat == "from")
        guard case .value(let running, _) = try await client.feed("tundra", ref: .from) else {
            Issue.record("Missing running From feed"); return
        }
        #expect(running.content?.chat == nil)
        #expect(running.reply != nil)
        clock.advance()
        for try await _ in client.replyStream("tundra", cid: "from") {}
        guard case .value(let done, _) = try await client.feed("tundra", ref: .from) else {
            Issue.record("Missing finished From feed"); return
        }
        #expect(done.content?.chat == nil)
        #expect(done.reply == nil)
        #expect(WatchTurn.lastWritten(in: done) == DemoData.reply)
    }

    @Test func DemoClearStartsFreshAndKeepsEarlierMessages() async throws {
        let (session, root) = try session()
        defer { session.leaveDemo(); try? FileManager.default.removeItem(at: root) }
        let client = try #require(session.store?.client)
        for ref in [ChatRef.thread("wisp-chat"), .from] {
            let cid = try #require(ref.seenID)
            guard case .value(let before, _) = try await client.feed("wisp", ref: ref) else {
                Issue.record("Missing original feed"); return
            }
            #expect(before.content?.canClear == true)
            #expect(try await client.clear("wisp", cid: cid).said == "cleared")
            guard case .value(let cleared, _) = try await client.feed("wisp", ref: ref),
                  case .value(let full, _) = try await client.feed("wisp", ref: ref, all: true) else {
                Issue.record("Missing cleared feed or full history"); return
            }
            let content = try #require(cleared.content)
            guard case .cleared(let marker) = try #require(content.items.first) else {
                Issue.record("Missing clear marker"); return
            }
            #expect(marker.key == "cleared-0")
            #expect(content.items.count == 1)
            #expect(content.canClear == false)
            #expect(content.archived == false)
            let original = try #require(before.content?.items)
            #expect(content.earlier == original.count)
            #expect(cleared.version != before.version)
            #expect(full.content?.earlier == 0)
            #expect(full.content?.items == original + [.cleared(marker)])
        }
    }

    @Test func DemoChoiceAnswerClosesCardAndRecordsAnswer() async throws {
        let (session, root) = try session()
        defer { session.leaveDemo(); try? FileManager.default.removeItem(at: root) }
        let client = try #require(session.store?.client)
        #expect(FeedRows.waitingQuestions(try await feed(client, "wisp")).first?.choices?.options.map(\.label)
                == ["Five-line summary", "A paragraph each", "Only the top three"])
        let request = ChoiceAnswerRequest(cid: "wisp-chat", file: "demo-question.md", picked: [2], other: nil)
        let answer = try await client.answer("wisp", request)
        #expect(answer.answer.picked == [2])
        #expect(try await client.answer("wisp", request) == answer)
        for cid in ["wisp-chat", "from"] {
            let result: Feed
            if cid == "from" {
                guard case .value(let from, _) = try await client.feed("wisp", ref: .from) else { Issue.record("Missing From"); return }
                result = from
            } else { result = try await feed(client, "wisp", cid: cid) }
            #expect(FeedRows.waitingQuestions(result).isEmpty)
            let sent = result.content?.items.compactMap { item -> SentItem? in
                if case .sent(let question) = item { return question } else { return nil }
            }
            guard let question = sent?.first(where: { $0.choices != nil }) else { Issue.record("Missing question"); return }
            #expect(question.answer?.picked == [2])
            #expect(!question.open)
        }
    }

    /// The demo is App Review's only way in: it must never answer as a server too old for this app, and its instances
    /// offer voice mode, which the review notes walk through.
    @Test func DemoServerIsAlwaysCompatibleAndOffersVoice() async throws {
        let (session, root) = try session()
        defer { session.leaveDemo(); try? FileManager.default.removeItem(at: root) }
        let client = try #require(session.store?.client)
        let version = try await client.version()
        #expect(ServerCompatibility.verdict(.success(version)) == .compatible(server: "demo"))
        #expect(ServerCompatibility.verdict(.success(version), minimum: ServerCompatibility.setupServerAPI)
                == .compatible(server: "demo"))
        guard case .value(let list, _) = try await client.instances() else { Issue.record("No instances"); return }
        #expect(list.instances.allSatisfy { $0.voiceMode == "on" })
    }

    @Test func DemoUnknownRouteReturnsServerError() async throws {
        let (session, root) = try session()
        defer { session.leaveDemo(); try? FileManager.default.removeItem(at: root) }
        let client = try #require(session.store?.client)
        let (data, response) = try await client.session.data(from: URL(string: "https://demo.shaft.invalid/app/v1/unknown")!)
        #expect((response as? HTTPURLResponse)?.statusCode == 404)
        let error = try SHAFTJSON.decoder().decode(ErrorBody.self, from: data)
        #expect(error.error.message == "Not available in the demo.")
    }

    @Test func DemoSessionBlocksOtherOrigins() async throws {
        let (session, root) = try session()
        defer { session.leaveDemo(); try? FileManager.default.removeItem(at: root) }
        let client = try #require(session.store?.client)
        for address in ["https://example.invalid/app/v1/instances", "http://demo.shaft.invalid/app/v1/instances",
                        "https://demo.shaft.invalid:8444/app/v1/instances"] {
            do {
                _ = try await client.session.data(from: URL(string: address)!)
                Issue.record("A non-demo origin was allowed")
            } catch let error as URLError { #expect(error.code == .notConnectedToInternet) }
        }
    }

    @Test func DemoWatchTurnUsesTheSameOfflineStream() async throws {
        let (session, root) = try session()
        defer { session.leaveDemo(); try? FileManager.default.removeItem(at: root) }
        let client = try #require(session.store?.client)
        let mid = OutgoingMessage.newMid()
        let sent = try await WatchTurn.send("A spoken sample", mid: mid, to: "ada", client: client)
        let reply = try await WatchTurn.reply(to: mid, in: "ada", chat: sent.chat, client: client, fallback: .en)
        #expect(reply?.text == DemoData.reply)
        #expect(reply?.failure == nil)
    }

    @Test func DemoRestartUsesFreshStateAndStorage() async throws {
        let (session, root) = try session()
        defer { session.leaveDemo(); try? FileManager.default.removeItem(at: root) }
        let directory = session.demoDirectory
        let client = try #require(session.store?.client)
        _ = try await client.answer("wisp", ChoiceAnswerRequest(cid: "wisp-chat", file: "demo-question.md", picked: [1], other: nil))
        session.leaveDemo()
        session.startDemo()
        #expect(session.demoDirectory != directory)
        let fresh = try #require(session.store?.client)
        #expect(FeedRows.waitingQuestions(try await feed(fresh, "wisp")).count == 1)
        #expect(session.store?.outbox.entries.isEmpty == true)
    }
    @Test func DemoLeaveDuringSendDoesNotRecreateStorage() async throws {
        let (session, root) = try session()
        defer { session.leaveDemo(); try? FileManager.default.removeItem(at: root) }
        let directory = try #require(session.demoDirectory)
        let outbox = try #require(session.store?.outbox)
        let held = HeldDemoSend(client: try #require(session.store?.client))
        outbox.sender = held
        let send = Task { await outbox.send(OutgoingMessage(text: "Leaving now"), to: "tundra") }
        while !(await held.started) { await Task.yield() }
        session.leaveDemo()
        await held.release()
        _ = await send.value
        #expect(!FileManager.default.fileExists(atPath: directory.path))
    }

    @Test func demoInstanceKeysManageMetadataInMemory() async throws {
        let (session, root) = try session()
        defer { session.leaveDemo(); try? FileManager.default.removeItem(at: root) }
        let client = try #require(session.store?.client)

        let initial = try await client.instanceKeys("tundra")
        #expect(initial.keys.map(\.name) == ["drive", "github", "lightbulb", "petshop", "sitter"])
        #expect(try await client.instanceKeys("ada").keys.isEmpty)

        let added = try await client.setInstanceKey("tundra", name: "linear", value: "demo-secret",
                                                    hosts: ["https://api.linear.app/graphql"])
        #expect(added.keys.map(\.name) == ["drive", "github", "lightbulb", "linear", "petshop", "sitter"])
        #expect(added.keys.first { $0.name == "linear" }?.hosts == ["api.linear.app"])

        let exists = await #expect(throws: APIError.self) {
            _ = try await client.setInstanceKey("tundra", name: "linear", value: "other", hosts: ["api.linear.app"])
        }
        #expect(exists?.status == 409 && exists?.code == "exists")

        let replaced = try await client.setInstanceKey("tundra", name: "linear", value: "other",
                                                       hosts: ["api.linear.app"], header: "X-Api-Key",
                                                       scheme: "", replace: true)
        #expect(replaced.keys.first { $0.name == "linear" }?.header == "X-Api-Key")
        #expect(replaced.keys.first { $0.name == "linear" }?.scheme == "")

        let refusedGoogle = await #expect(throws: APIError.self) {
            _ = try await client.setInstanceKey("tundra", name: "drive", value: "other",
                                                hosts: ["docs.googleapis.com"], replace: true)
        }
        #expect(refusedGoogle?.status == 409 && refusedGoogle?.code == "refused")

        let afterDelete = try await client.deleteInstanceKey("tundra", name: "linear")
        #expect(afterDelete.keys.map(\.name) == ["drive", "github", "lightbulb", "petshop", "sitter"])

        let missing = await #expect(throws: APIError.self) {
            _ = try await client.deleteInstanceKey("tundra", name: "linear")
        }
        #expect(missing?.status == 404 && missing?.code == "not_found")
    }

    @Test func demoInstanceAccountRevealsChangesAndRefusesReplace() async throws {
        let (session, root) = try session()
        defer { session.leaveDemo(); try? FileManager.default.removeItem(at: root) }
        let client = try #require(session.store?.client)

        let initial = try await client.instanceKeys("tundra")
        let sitter = try #require(initial.keys.first { $0.name == "sitter" })
        #expect(sitter.isAccount)
        #expect(sitter.hosts == ["sitter.example"])
        #expect(sitter.address == "operator@example.com")
        #expect(sitter.account == InstanceKeyAccount(state: "registered"))

        let revealed = try await client.revealInstanceAccount("tundra", name: "sitter")
        #expect(revealed.name == "sitter")
        #expect(revealed.username == "operator@example.com")
        #expect(!revealed.password.isEmpty)

        for nonAccount in ["github", "drive", "petshop", "missing"] {
            let error = await #expect(throws: APIError.self) {
                _ = try await client.revealInstanceAccount("tundra", name: nonAccount)
            }
            #expect(error?.status == 404 && error?.code == "not_found")
        }

        let refusedReplace = await #expect(throws: APIError.self) {
            _ = try await client.setInstanceKey("tundra", name: "sitter", value: "other",
                                                hosts: ["sitter.example"], replace: true)
        }
        #expect(refusedReplace?.status == 409 && refusedReplace?.code == "refused")

        let renamed = try await client.changeInstanceAccount("tundra", name: "sitter", username: "new@sitter.example")
        #expect(renamed.keys.first { $0.name == "sitter" }?.address == "new@sitter.example")
        #expect(try await client.revealInstanceAccount("tundra", name: "sitter").password == revealed.password)

        let rotatedPassword = "R0tated-S1tter!4321"
        _ = try await client.changeInstanceAccount("tundra", name: "sitter", password: rotatedPassword)
        let afterRotate = try await client.revealInstanceAccount("tundra", name: "sitter")
        #expect(afterRotate.username == "new@sitter.example")
        #expect(afterRotate.password == rotatedPassword)

        let bad = await #expect(throws: APIError.self) {
            _ = try await client.changeInstanceAccount("tundra", name: "sitter", password: "bad\nline-secret")
        }
        #expect(bad?.status == 400 && bad?.code == "bad_request")
        #expect(bad?.message.contains("line-secret") == false)

        _ = try await client.deleteInstanceKey("tundra", name: "sitter")
        let deleted = await #expect(throws: APIError.self) {
            _ = try await client.revealInstanceAccount("tundra", name: "sitter")
        }
        #expect(deleted?.status == 404 && deleted?.code == "not_found")
    }

    @Test func demoLoginRejectsStaleDigestAndAllowsCorrection() async throws {
        let (session, root) = try session()
        defer { session.leaveDemo(); try? FileManager.default.removeItem(at: root) }
        let client = try #require(session.store?.client)
        let initial = try await client.instanceKeys("tundra")
        let login = try #require(initial.keys.first { $0.name == "petshop" }?.login)
        #expect(login.state == "waiting")
        #expect(login.hosts == ["api.petshop.example"])

        let stale = await #expect(throws: APIError.self) {
            _ = try await client.fillInstanceLogin("tundra", name: "petshop", username: "operator",
                                                  password: "example", digest: String(repeating: "0", count: 32))
        }
        #expect(stale?.status == 409 && stale?.code == "changed")
        let failed = try await client.fillInstanceLogin("tundra", name: "petshop", username: "operator",
                                                       password: "wrong", digest: login.digest)
        let failedRow = try #require(failed.keys.first { $0.name == "petshop" })
        #expect(failedRow.address == "operator")
        #expect(failedRow.login?.state == "failed")
        #expect(failedRow.login?.problem == "The service refused the sign-in.")

        let ready = try await client.fillInstanceLogin("tundra", name: "petshop", username: "",
                                                      password: "example", digest: login.digest)
        let readyRow = try #require(ready.keys.first { $0.name == "petshop" })
        #expect(readyRow.address == "operator")
        #expect(readyRow.login?.state == "ready")
        #expect(readyRow.login?.problem == nil)
    }

    @Test func demoLoginSendsACodeAndAllowsAnotherTryAfterRefusal() async throws {
        let (session, root) = try session()
        defer { session.leaveDemo(); try? FileManager.default.removeItem(at: root) }
        let client = try #require(session.store?.client)
        let initial = try await client.instanceKeys("tundra")
        let login = try #require(initial.keys.first { $0.name == "lightbulb" }?.login)
        #expect(login.state == "waiting")
        #expect(login.needs == ["username"])
        #expect(login.hosts == ["api.lightbulb.example"])
        #expect(login.code?.sends == true)
        #expect(login.code?.sent == false)

        let saved = try await client.fillInstanceLogin("tundra", name: "lightbulb", username: "operator",
                                                      password: "", digest: login.digest)
        let pending = try #require(saved.keys.first { $0.name == "lightbulb" }?.login)
        #expect(pending.state == "code")
        #expect(pending.code?.sent == true)

        let resend = try await client.sendInstanceLoginCode("tundra", name: "lightbulb")
        #expect(resend.warning == "Wait a minute before asking for another code.")
        #expect(resend.keys == saved.keys)

        let refused = try await client.enterInstanceLoginCode("tundra", name: "lightbulb", code: "000000")
        let waiting = try #require(refused.keys.first { $0.name == "lightbulb" }?.login)
        #expect(waiting.state == "code")
        #expect(waiting.problem == "The service refused the code.")

        let signedIn = try await client.enterInstanceLoginCode("tundra", name: "lightbulb", code: "0A-234")
        let ready = try #require(signedIn.keys.first { $0.name == "lightbulb" }?.login)
        #expect(ready.state == "ready")
        #expect(ready.problem == nil)
        #expect(ready.code?.sent == false)
    }

    @Test func demoStandingOrdersListAddDropRestoreAndValidate() async throws {
        let (session, root) = try session()
        defer { session.leaveDemo(); try? FileManager.default.removeItem(at: root) }
        let client = try #require(session.store?.client)

        let initial = try await client.orders("tundra")
        #expect(initial.maxText == 1000)
        #expect(initial.maxOrders == 40)
        #expect(initial.orders.map(\.id) == ["o28", "o31"])
        #expect(initial.orders[0].by == "operator" && initial.orders[0].refusals == 2)
        #expect(initial.orders[1].by == "instance" && initial.orders[1].refusals == 0)
        #expect(initial.dropped.map(\.id) == ["o30", "o29"])
        #expect(initial.dropped[0].droppedBy == "instance" && !initial.dropped[0].asked.isEmpty)
        #expect(initial.dropped[1].replacedBy == "o31")
        #expect(try await client.orders("ada").orders.isEmpty)

        let text = "Summarize every thread decision.\nInclude owners and dates."
        let added = try await client.addOrder("tundra", text: text)
        #expect(added.orders.map(\.id) == ["o28", "o31", "o32"])
        #expect(added.orders.last?.text == text)

        let duplicate = try await client.addOrder("tundra", text: text)
        #expect(duplicate.orders.map(\.id) == ["o28", "o31", "o32"])

        let caseDuplicate = try await client.addOrder("tundra", text: text.uppercased())
        #expect(caseDuplicate.orders.map(\.id) == ["o28", "o31", "o32"])

        let street = try await client.addOrder("ada", text: "Use Straße spelling.")
        #expect(street.orders.map(\.id) == ["o1"])
        let casefoldDuplicate = try await client.addOrder("ada", text: "USE STRASSE SPELLING.")
        #expect(casefoldDuplicate.orders.map(\.id) == ["o1"])

        let empty = await #expect(throws: APIError.self) {
            _ = try await client.addOrder("tundra", text: "   ")
        }
        #expect(empty?.status == 400 && empty?.code == "bad_request")

        let tooLong = await #expect(throws: APIError.self) {
            _ = try await client.addOrder("tundra", text: String(repeating: "x", count: 1001))
        }
        #expect(tooLong?.status == 400 && tooLong?.code == "bad_request")

        let dropped = try await client.dropOrder("tundra", id: "o32")
        #expect(dropped.orders.map(\.id) == ["o28", "o31"])
        #expect(dropped.dropped.first?.id == "o32")
        #expect(dropped.dropped.first?.droppedBy == "operator")

        let alreadyDropped = await #expect(throws: APIError.self) {
            _ = try await client.dropOrder("tundra", id: "o32")
        }
        #expect(alreadyDropped?.status == 409 && alreadyDropped?.code == "refused")

        // Dropping > 20 orders limits only the response to 20; dropping an older dropped id still returns 409, not 404.
        _ = try await client.dropOrder("ada", id: "o1")
        for index in 2...22 {
            let created = try await client.addOrder("ada", text: "Temporary rule \(index)")
            let id = try #require(created.orders.last?.id)
            let after = try await client.dropOrder("ada", id: id)
            #expect(after.dropped.count <= 20)
        }
        let adaAfterDrops = try await client.orders("ada")
        #expect(adaAfterDrops.dropped.count == 20)
        #expect(!adaAfterDrops.dropped.contains(where: { $0.id == "o1" }))
        let oldDropped = await #expect(throws: APIError.self) {
            _ = try await client.dropOrder("ada", id: "o1")
        }
        #expect(oldDropped?.status == 409 && oldDropped?.code == "refused")

        let missingOrder = await #expect(throws: APIError.self) {
            _ = try await client.dropOrder("tundra", id: "o999")
        }
        #expect(missingOrder?.status == 404 && missingOrder?.code == "not_found")

        let badID = await #expect(throws: APIError.self) {
            _ = try await client.dropOrder("tundra", id: "invalid")
        }
        #expect(badID?.status == 400 && badID?.code == "bad_request")

        let restored = try await client.addOrder("tundra", text: initial.dropped[0].text)
        #expect(restored.orders.last?.id == "o33")
        #expect(restored.orders.last?.text == initial.dropped[0].text)
    }

    @Test func demoUrgentAlertsListCancelAndValidate() async throws {
        let (session, root) = try session()
        defer { session.leaveDemo(); try? FileManager.default.removeItem(at: root) }
        let client = try #require(session.store?.client)

        let initial = try await client.urgentAlerts("tundra")
        #expect(initial.alerts.map(\.id) == ["u4", "u5"])
        #expect(initial.alerts[0].sentCount == 1 && initial.alerts[0].lastSentAt != nil)
        #expect(initial.alerts[1].sentCount == 0 && initial.alerts[1].lastSentAt == nil)
        #expect(initial.ended.map(\.id) == ["u3", "u2", "u1"])
        #expect(initial.ended.map(\.endedBy) == ["expired", "instance", "operator"])
        #expect(initial.devices.contains { $0.platform == "ios" && $0.timeSensitive == "enabled" })
        #expect(try await client.urgentAlerts("ada").alerts.isEmpty)

        let cancelled = try await client.cancelUrgentAlert("tundra", id: "u5")
        #expect(cancelled.alerts.map(\.id) == ["u4"])
        #expect(cancelled.ended.first?.id == "u5")
        #expect(cancelled.ended.first?.endedBy == "operator")
        #expect(cancelled.ended.first?.endedAt != nil)

        let alreadyEnded = await #expect(throws: APIError.self) {
            _ = try await client.cancelUrgentAlert("tundra", id: "u5")
        }
        #expect(alreadyEnded?.status == 409 && alreadyEnded?.code == "refused")

        let missing = await #expect(throws: APIError.self) {
            _ = try await client.cancelUrgentAlert("tundra", id: "u999")
        }
        #expect(missing?.status == 404 && missing?.code == "not_found")

        let badID = await #expect(throws: APIError.self) {
            _ = try await client.cancelUrgentAlert("tundra", id: "invalid")
        }
        #expect(badID?.status == 400 && badID?.code == "bad_request")
    }

}

/// The reply stays running until the test has inspected it, even when requests take a long time.
private final class DemoReplyClock: Sendable {
    private let time = Mutex(Date())
    var now: Date { time.withLock { $0 } }

    func advance() { time.withLock { $0 = $0.addingTimeInterval(1.65) } }
}

/// Hold a real client send before its upload starts, so leaving during that suspension is deterministic.
private actor HeldDemoSend: MessageSending {
    let client: APIClient
    var started = false
    private var continuation: CheckedContinuation<Void, Never>?

    init(client: APIClient) { self.client = client }

    func send(_ instance: String, _ message: OutgoingMessage) async throws -> SendResponse {
        await withCheckedContinuation {
            continuation = $0
            started = true
        }
        return try await client.send(instance, message)
    }

    func release() { continuation?.resume(); continuation = nil }
}
