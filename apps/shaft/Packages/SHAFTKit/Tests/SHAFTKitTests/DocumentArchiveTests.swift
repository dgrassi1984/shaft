import Foundation
import Testing
@testable import SHAFTKit

struct DocumentArchiveTests {
    private static let detail = """
        {
          "id": "doc_example", "section": "s1", "title": "Field notes",
          "instance": "wisp", "path": "old/notes.md", "file": "gone",
          "moved_to": "new/notes.md", "problem": "A later change is too large.",
          "trashed": "2026-12-03T10:00:00Z", "added": "2026-12-01T10:00:00Z",
          "at": "2026-12-02T10:00:00Z", "by": "operator", "sha": "abc",
          "bytes": 24, "versions": 2, "open_comments": 1,
          "text": "# Field notes",
          "threads": [
            {
              "id": "c1", "doc": "old/notes.md", "by": "operator", "state": "open",
              "created": "2026-12-02T10:00:00Z", "doc_changed": false, "unsectioned": [],
              "posts": [
                {"pid": "p1", "by": "operator", "text": "Add the date.", "ts": "2026-12-02T10:00:00Z", "unsent": false}
              ]
            }
          ]
        }
        """

    @Test func decodesDetailAndArchiveListing() throws {
        let detail = try decode(ArchivedDocumentDetail.self, Self.detail)
        let doc = detail.document
        #expect(doc.id == "doc_example")
        #expect(doc.title == "Field notes")
        #expect(doc.section == "s1")
        #expect(doc.instance == "wisp")
        #expect(doc.path == "old/notes.md")
        #expect(doc.file == "gone")
        #expect(doc.movedTo == "new/notes.md")
        #expect(doc.problem == "A later change is too large.")
        let trashed = try #require(doc.trashed)
        #expect(trashed > doc.at && doc.at > doc.added)
        #expect(doc.by == "operator")
        #expect(doc.sha == "abc")
        #expect(doc.bytes == 24)
        #expect(doc.versions == 2)
        #expect(doc.openComments == 1)
        #expect(detail.text == "# Field notes")
        #expect(detail.threads.first?.posts.first?.text == "Add the date.")

        let archive = try decode(DocumentArchive.self, """
            {"documents": [\(Self.detail)], "sections": [{"id":"s1","title":"Wisp","instance":"wisp"}],
             "folders": {"wisp":["", "old"]}, "backup": {"at":"2026-12-04T10:00:00Z","kept":2,"bytes":4096}}
            """)
        #expect(archive.documents == [doc])
        #expect(archive.sections.first?.instance == "wisp")
        #expect(archive.folders["wisp"] == ["", "old"])
        #expect(archive.backup.at != nil)
        #expect(archive.backup.kept == 2)
        #expect(archive.backup.bytes == 4096)
    }

    @Test func acceptsMissingNullableFieldsAndUnknownFields() throws {
        let archive = try decode(DocumentArchive.self, """
            {"documents":[\(row("doc_example", "s1", title: "Plan", path: "plan.md", day: 2, file: "future"))],
             "sections":[{"id":"s1","title":"Wisp","unknown":true}],
             "folders":{}, "backup":{"kept":0,"bytes":0}, "unknown":[]}
            """)
        let doc = try #require(archive.documents.first)
        #expect(!archive.canLead)
        #expect(!archive.canLabel)
        #expect(!archive.canSort)
        #expect(doc.labels.isEmpty)
        #expect(!doc.leads)
        #expect(doc.waiting.isEmpty)
        #expect(doc.file == "future")
        #expect(doc.movedTo == nil)
        #expect(doc.problem == nil)
        #expect(doc.trashed == nil)
        #expect(archive.sections.first?.instance == nil)
        #expect(archive.backup.at == nil)

        let minimum = try decode(ArchivedDocumentDetail.self, """
            {\(rowFields("doc_example", "s1", title: "Plan", path: "plan.md", day: 2)),
             "text":"", "threads":[]}
            """)
        #expect(minimum.document.trashed == nil)
        #expect(minimum.threads.isEmpty)
        #expect(!minimum.canLead)
        #expect(!minimum.canLabel)
        #expect(minimum.document.labels.isEmpty)
        #expect(minimum.links.isEmpty)
        #expect(!minimum.document.leads)
        #expect(minimum.document.waiting.isEmpty)
    }

    @Test func decodesLeadingDocumentAndWaitingTexts() throws {
        let fields = """
            \(rowFields("doc_example", "s1", title: "Plan", path: "plan.md", day: 2)),
            "leads":true, "waiting":[
                {"id":"p1","at":"2026-12-03T10:00:00Z","why":"Both changed the same words.","reason":"conflict",
                 "by":"moth","by_can_read":false},
                {"id":"p2","at":"2026-12-03T10:00:00Z","why":"An earlier server sent this text."}
            ]
            """
        let archive = try decode(DocumentArchive.self, """
            {"documents":[{\(fields)}], "sections":[], "folders":{}, "backup":{"kept":0,"bytes":0}, "can_lead":true}
            """)
        let detail = try decode(ArchivedDocumentDetail.self, """
            {\(fields), "text":"Current text", "threads":[], "can_lead":true}
            """)
        #expect(archive.canLead)
        #expect(detail.canLead)
        #expect(archive.documents == [detail.document])
        #expect(detail.document.leads)
        let waiting = try #require(detail.document.waiting.first)
        #expect(waiting.id == "p1")
        #expect(waiting.at > detail.document.at)
        #expect(waiting.why == "Both changed the same words.")
        #expect(detail.document.waiting.map(\.reason) == ["conflict", ""])
        #expect(detail.document.waiting.map(\.byCanRead) == [false, true])
    }

    @Test func sortingMetadataDecodesWithOlderServerFallbacks() throws {
        let old = try decode(ArchivedDocument.self, labelRow("old", labels: []))
        #expect(old.shownTitle == old.title)
        #expect(old.about == nil)
        #expect(!old.working)
        #expect(old.sorted)

        let row = labelRow("new", labels: [("topic", "Garden")])
        let doc = try decode(ArchivedDocument.self, """
            \(row.dropLast()), "shown_title":"In the garden", "about":null, "working":true, "sorted":false}
            """)
        #expect(doc.shownTitle == "In the garden")
        #expect(doc.about == nil)
        #expect(doc.working)
        #expect(!doc.sorted)
        #expect(doc.topic == "Garden")
        #expect(doc.labels.first?.knownKind == .topic)

        let oldIntake = try decode(ArchiveIntake.self, #"{"on":true,"instances":[]}"#)
        #expect(oldIntake.sorting == nil)
        let intake = try decode(ArchiveIntake.self, """
            {"on":true,"instances":[],"sorting":{"waiting":3,"held":[{"instance":"wisp","why":"Model is paused."}]}}
            """)
        #expect(intake.sorting?.waiting == 3)
        #expect(intake.sorting?.held.map(\.instance) == ["wisp"])
        #expect(intake.sorting?.held.map(\.why) == ["Model is paused."])
    }

    @Test func homeSeparatesTopicsOtherWorkingAndTrash() throws {
        let archive = try browserArchive()
        let browser = ArchiveBrowser(archive)
        #expect(archive.canSort)
        #expect(browser.recent.map(\.id) == ["about", "title", "server", "waiting", "other", "previous"])
        #expect(browser.topics.compactMap(\.name) == ["Garden", "Work"])
        #expect(browser.topics.map(\.count) == [3, 1])
        #expect(browser.other.map(\.id) == ["other", "seventh"])
        #expect(browser.documents(in: .folder("")).map(\.id) == ["waiting"])
        #expect(browser.workingCount == 2)
        #expect(browser.working.map(\.id) == ["ada", "wisp"])
        #expect(browser.working.map { $0.documents.map(\.id) } == [["working-older"], ["working-newest"]])
        #expect(browser.waiting == 1)
        #expect(browser.trash.map(\.id) == ["trash"])
        #expect(browser.titles["title"] == "Soil report")
    }

    /// The first hours: nothing has a topic yet, and a flat list was all there was to go by.
    @Test func whatIsStillToBeSortedIsFoundByFolderUntilItHasATopic() throws {
        func archive(_ sorted: String) throws -> DocumentArchive {
            let rows = [("a", "field-notes/one.md"), ("b", "Field-Notes/deep/two.md"), ("c", "work/three.md"), ("d", "four.md"),
                        ("e", "drafts/five.md")].map { id, path in
                """
                {"id":"\(id)","section":"s1","title":"File","instance":"wisp","path":"\(path)","file":"there",
                 "at":"2026-12-0\(id == "a" ? 2 : 1)T12:00:00Z","added":"2026-11-01T10:00:00Z","by":"wisp","sha":"abc",
                 "bytes":24,"versions":1,"open_comments":0,"working":\(id == "e"),\(id == "a" || id == "c" ? sorted : #""sorted":false"#)}
                """
            }
            return try decode(DocumentArchive.self, """
                {"documents":[\(rows.joined(separator: ","))],"sections":[],"folders":{},"backup":{"kept":0,"bytes":0},"can_sort":true}
                """)
        }
        let first = ArchiveBrowser(try archive(#""sorted":false"#))
        #expect(first.folders.map(\.name) == ["Field notes", "Work", nil])
        #expect(first.folders.map(\.count) == [2, 1, 1])
        #expect(first.documents(in: .folder("field-notes")).map(\.id) == ["a", "b"])
        #expect(first.topics.isEmpty && first.other.isEmpty)
        let later = ArchiveBrowser(try archive(#""sorted":true,"labels":[{"kind":"topic","name":"Garden","by":"shaft"}]"#))
        #expect(later.folders.map(\.count) == [1, 1])
        #expect(later.folders.map(\.id) == [.folder("field-notes"), .folder("")])
        #expect(later.topics.map(\.count) == [2])
    }

    @Test func topicTagsAndChangeMonthGroups() throws {
        let browser = ArchiveBrowser(try browserArchive())
        let garden = ArchiveBrowser.Topic.named("garden")
        let documents = browser.documents(in: garden)
        #expect(documents.map(\.id) == ["about", "title", "previous"])
        #expect(browser.tags(in: garden) == ["soil", "beds", "g1", "g2", "g3", "g4", "g5", "g6"])
        let groups = ArchiveBrowser.months(Array(documents.reversed()), calendar: Self.browserCalendar)
        #expect(groups.map { $0.documents.map(\.id) } == [["about", "title"], ["previous"]])
        #expect(groups.map(\.id) == ["2026-12", "2026-11"].compactMap { ArchivePeriod($0)?.start })
        let tagged = browser.months(in: garden, tag: "BEDS", calendar: Self.browserCalendar)
        #expect(tagged.map { $0.documents.map(\.id) } == [["about"]])
    }

    @Test func combinesTopicInstancePeriodAndLabelFilters() throws {
        let browser = ArchiveBrowser(try browserArchive())
        var filters = ArchiveBrowser.Filters()
        let now = try #require(ArchivePeriod("2026-12-19")?.start)
        let calendar = Self.browserCalendar
        filters.topic = .named("garden")
        filters.instance = "wisp"
        filters.period = .week
        #expect(browser.filtered(filters, now: now, calendar: calendar).map(\.id) == ["about"])
        filters.period = .month
        #expect(browser.filtered(filters, now: now, calendar: calendar).map(\.id) == ["about", "title"])
        filters.period = .year
        #expect(browser.filtered(filters, now: now, calendar: calendar).map(\.id) == ["about", "title", "previous"])
        filters.labels.tag = "Soil"
        filters.period = .chosen(try #require(ArchivePeriod("2026-11")))
        #expect(browser.filtered(filters, now: now, calendar: calendar).map(\.id) == ["previous"])
        filters.topic = .other
        #expect(browser.filtered(filters, now: now, calendar: calendar).isEmpty)
    }

    @Test func searchMergesMetadataAndPassagesWithWorkingNotesLast() throws {
        let browser = ArchiveBrowser(try browserArchive())
        let text = try decode(ArchiveFind.self, """
            {"q":"soil","results":[{"id":"working-older","passages":[]},{"id":"server","passages":[
             {"before":"Deep ","match":"soil","after":" here"}]},{"id":"about","passages":[]},{"id":"trash","passages":[]}]}
            """)
        let matches = browser.search(" SOIL ", text: text)
        #expect(matches.documents.map(\.id) == ["about", "title", "server"])
        #expect(matches.working.map(\.id) == ["working-newest", "working-older"])
        #expect(matches.passages["server"]?.first?.match == "soil")
        #expect(browser.search("notes.md", text: nil).documents.count == browser.documents.count)
        #expect(browser.search(" ", text: text).documents.isEmpty)
    }

    private static var browserCalendar: Calendar {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(secondsFromGMT: 0)!
        calendar.firstWeekday = 2
        return calendar
    }

    private func browserArchive() throws -> DocumentArchive {
        func document(_ id: String, _ date: String, instance: String = "wisp", details: String = "") -> String {
            """
            {"id":"\(id)","section":"s1","title":"File","instance":"\(instance)","path":"notes.md","file":"there",
             "at":"\(date)T12:00:00Z","added":"2026-11-01T10:00:00Z","by":"operator","sha":"abc",
             "bytes":24,"versions":1,"open_comments":0\(details)}
            """
        }
        let garden = #"[{"kind":"topic","name":"Garden","by":"operator"},{"kind":"tag","name":"soil","by":"operator"}"#
        let tags = (1...8).map { #",{"kind":"tag","name":"g\#($0)","by":"operator"}"# }.joined()
        let docs = [
            document("previous", "2026-11-20", details: #","labels":\#(garden)]"#),
            document("other", "2026-12-03"),
            document("seventh", "2026-11-19"),
            document("title", "2026-12-10", details: #","shown_title":"Soil report","labels":\#(garden + tags)]"#),
            document("about", "2026-12-18", details: #","about":"Use new soil.","labels":\#(garden),{"kind":"tag","name":"beds","by":"operator"}]"#),
            document("waiting", "2026-12-04", details: #","sorted":false"#),
            document("server", "2026-12-06", details: #","labels":[{"kind":"topic","name":"Work","by":"operator"}]"#),
            document("working-newest", "2026-12-21", details: #","working":true,"shown_title":"Soil log""#),
            document("working-older", "2026-12-02", instance: "ada", details: #","working":true,"sorted":false"#),
            document("trash", "2026-12-22", details: #","trashed":"2026-12-23T12:00:00Z","shown_title":"Soil""#)
        ]
        return try decode(DocumentArchive.self, """
            {"documents":[\(docs.joined(separator: ","))],"sections":[],"folders":{},
             "backup":{"kept":0,"bytes":0},"can_sort":true}
            """)
    }

    @Test func waitingComparisonDefaultsToFullAcceptableText() throws {
        let detail = try decode(ArchivedWaitingTextDetail.self, """
            {"id":"p1","at":"2026-12-03T10:00:00Z","why":"Both changed the same words.",
             "text":"Waiting text","now":"Current text","sha":"abc"}
            """)
        #expect(detail.reason == "")
        #expect(!detail.cut)
        #expect(detail.canAccept)
        #expect(detail.taken == nil)
    }

    @Test func documentsListingDistinguishesSupportFromEmptyMembership() throws {
        let old = try decode(DocsList.self, #"{"dir":"notes/docs","max_bytes":262144,"docs":[]}"#)
        let unavailable = try decode(DocsList.self, #"{"dir":"notes/docs","max_bytes":262144,"docs":[],"archive":null}"#)
        let empty = try decode(DocsList.self, """
            {"dir":"notes/docs","max_bytes":262144,"docs":[],"archive":{"docs":{},"folders":[]}}
            """)
        let supported = try decode(DocsList.self, """
            {"dir":"notes/docs","max_bytes":262144,"docs":[],
             "archive":{"docs":{"notes/field.md":"doc_example"},"folders":["","notes"],
                        "readers":[{"instance":"example","level":"propose","via":"all"}],"future":true}}
            """)
        #expect(old.archive == nil)
        #expect(unavailable.archive == nil)
        #expect(empty.archive?.docs == [:])
        #expect(empty.archive?.readers == nil)
        #expect(supported.archive?.docs == ["notes/field.md": "doc_example"])
        #expect(supported.archive?.folders == ["", "notes"])
        #expect(supported.archive?.readers == [ArchiveReader(instance: "example", level: .propose, via: "all")])
        let roundTrip = try SHAFTJSON.decoder().decode(DocsList.self, from: SHAFTJSON.encoder().encode(supported))
        #expect(roundTrip == supported)
    }

    @Test func groupsBySectionAndFiltersTitlesAndPathsIncludingTrash() throws {
        let rows = [
            row("older", "a", title: "Other", path: "plan/accent.md", day: 2),
            row("second", "b", title: "Unrelated", path: "ledger.md", day: 3, file: "deleted"),
            row("trash-old", "b", title: "Plán", path: "old.md", day: 2, trashed: true),
            row("newest", "a", title: "Plán", path: "notes.md", day: 4),
            row("trash-new", "a", title: "Earlier", path: "plan/draft.md", day: 5, trashed: true)
        ]
        let archive = try decode(DocumentArchive.self, """
            {"documents":[\(rows.joined(separator: ","))],
             "sections":[{"id":"b","title":"Deleted section","instance":null},{"id":"a","title":"Active","instance":"wisp"}],
             "folders":{}, "backup":{"at":null,"kept":0,"bytes":0}}
            """)
        let all = archive.grouped(matching: "")
        #expect(all.sections.map(\.title) == ["Active", "Deleted section"])
        #expect(all.sections.map { $0.documents.map(\.id) } == [["newest", "older"], ["second"]])
        #expect(all.trash.map(\.id) == ["trash-new", "trash-old"])

        let filtered = archive.grouped(matching: " PLAN ")
        #expect(filtered.sections.map(\.id) == ["a"])
        #expect(filtered.sections.first?.documents.map(\.id) == ["newest", "older"])
        #expect(filtered.trash.map(\.id) == ["trash-new", "trash-old"])
        #expect(archive.grouped(matching: "absent").sections.isEmpty)
        #expect(archive.grouped(matching: "absent").trash.isEmpty)
    }

    @Test func decodesLabelsAndLinksWithFutureKinds() throws {
        let doc = labelRow("doc_example", labels: [("collection", "Fieldwork"), ("future", "Example")])
        let archive = try decode(DocumentArchive.self, """
            {"documents":[\(doc)], "sections":[], "folders":{}, "backup":{"kept":0,"bytes":0}, "can_label":true}
            """)
        let detail = try decode(ArchivedDocumentDetail.self, """
            \(doc.dropLast()), "text":"Example", "threads":[], "can_label":true, "links":[
              {"id":"lnk_example","kind":"cites","way":"in","document":"doc_other","title":"Other notes",
               "by":"operator","at":"2026-12-01T10:00:00Z","deleted":false,"trashed":false,"words":"Example"},
              {"id":"lnk_future","kind":"future","way":"sideways","document":"doc_gone","title":null,
               "by":"operator","at":"2026-12-01T10:00:00Z","deleted":true,"trashed":false,"words":null}
            ]}
            """)
        #expect(archive.canLabel)
        #expect(detail.canLabel)
        #expect(archive.documents == [detail.document])
        #expect(detail.document.labels.first?.knownKind == .collection)
        #expect(detail.document.labels.first?.by == "operator")
        #expect(detail.document.labels.last?.kind == "future")
        #expect(detail.document.labels.last?.knownKind == nil)
        #expect(detail.links.first?.words == "Example")
        #expect(detail.links.last?.kind == "future")
        #expect(detail.links.last?.title == nil)
    }

    @Test func filtersUseCaseInsensitiveEqualityAndCombineKinds() throws {
        let doc = try decode(ArchivedDocument.self, labelRow("doc_example", labels: [
            ("collection", "Fieldwork"), ("tag", "Birds"), ("person", "Ada"), ("future", "Extra")
        ]))
        #expect(ArchiveFilters(collection: "FIELDWORK", tag: "birds", person: "aDA").includes(doc))
        #expect(!ArchiveFilters(tag: "Bird").includes(doc))
        #expect(!ArchiveFilters(collection: "Birds").includes(doc))
        #expect(!ArchiveFilters(tag: "Extra").includes(doc))
        #expect(!ArchiveFilters(collection: "Fieldwork", person: "Grace").includes(doc))
    }

    @Test func periodUsesIntervalOverlapOrTheDocumentDate() throws {
        let labelled = try decode(ArchivedDocument.self, labelRow("doc_example", labels: [
            ("date", "2024"), ("date", "2026-04"), ("date", "2026-05-01")
        ]))
        let fallback = try decode(ArchivedDocument.self, labelRow("doc_other", labels: []))
        for name in ["2024-02-29", "2026-04-30", "2026-05", "2026"] {
            let period = try #require(ArchivePeriod(name))
            #expect(ArchiveFilters(period: period).includes(labelled))
        }
        for name in ["2025", "2026-03-31", "2026-05-02", "2026-12"] {
            let period = try #require(ArchivePeriod(name))
            #expect(!ArchiveFilters(period: period).includes(labelled))
        }
        let day = try #require(ArchivePeriod("2026-12-02"))
        let nextDay = try #require(ArchivePeriod("2026-12-03"))
        #expect(ArchiveFilters(period: day).includes(fallback))
        #expect(!ArchiveFilters(period: nextDay).includes(fallback))
        #expect(ArchivePeriod("2026-02-29") == nil)
        #expect(ArchivePeriod("2026-4") == nil)
    }

    @Test func timelineUsesTheNewestLabelThenFallsBackToTheDocumentDate() throws {
        let documents = try [
            labelRow("multiple", labels: [("date", "2026-03"), ("date", "2026-05-10"), ("date", "2026")]),
            labelRow("year", labels: [("date", "2026")]),
            labelRow("fallback", labels: []),
            labelRow("same-month", labels: [("date", "2026-05-01")]),
            row("trash", "s1", title: "Discarded", path: "discarded.md", day: 5, trashed: true)
        ].map { try decode(ArchivedDocument.self, $0) }
        let groups = DocumentArchive.timeline(documents)
        #expect(groups.map { $0.documents.map(\.id) } == [["fallback"], ["multiple", "same-month"], ["year"]])
        #expect(groups.map { $0.month.yearOnly } == [false, false, true])
        #expect(groups.map { $0.month.start } == ["2026-12", "2026-05", "2026"].compactMap { ArchivePeriod($0)?.start })
    }

    @Test func sendsFindLabelWorkingAndCitationRoutes() async throws {
        let server = StubServer { request in
            switch (request.method, request.path) {
            case ("GET", "/app/v1/archive/find"):
                .json(200, #"{"q":"a & b","results":[{"id":"doc_example","passages":[{"before":"Read ","match":"a","after":" here"}]}]}"#)
            case ("POST", "/app/v1/archive/label"):
                .json(200, #"{"labels":[{"kind":"tag","name":"Birds","by":"operator"}]}"#)
            case ("POST", "/app/v1/archive/label/rename"):
                .json(200, #"{"changed":2}"#)
            case ("POST", "/app/v1/archive/working"):
                .json(200, #"{"said":"Done."}"#)
            case ("POST", "/app/v1/archive/link"):
                .json(200, #"{"id":"lnk_example"}"#)
            case ("POST", "/app/v1/archive/link/remove"):
                .json(200, #"{"said":"Done."}"#)
            case ("GET", "/app/v1/archive/citation"):
                .json(200, """
                    {"link":"lnk_example","from":{"id":"doc_other","title":"Other notes"},
                     "document":{"id":"doc_example","title":"Field notes","trashed":false},
                     "version":{"id":7,"at":"2026-12-02T10:00:00Z","by":"operator"},
                     "text":"Read a here","anchor":{"exact":"a","prefix":"Read ","suffix":" here","start":5},
                     "changed":true,"now":{"how":"rewritten","exact":"b"}}
                    """)
            default: .json(404, "{}")
            }
        }
        let client = server.client
        let label = ArchiveLabelName(kind: .tag, name: "Birds")
        #expect(try await client.findArchive("a & b").results.first?.passages.first?.match == "a")
        #expect(try await client.labelArchiveDoc("doc_example", add: [label], remove: []).first?.name == "Birds")
        #expect(try await client.renameArchiveLabel(label, to: nil) == 2)
        #expect(try await client.linkArchiveDoc("doc_example", to: "doc_other", kind: .revises).id == "lnk_example")
        let anchor = CommentAnchor(exact: "a", prefix: "Read ", suffix: " here", start: 5)
        #expect(try await client.citeArchiveDoc("doc_other", to: "doc_example", sha: "abc", anchor: anchor).id == "lnk_example")
        #expect(try await client.removeArchiveLink("lnk_example").said == "Done.")
        let citation = try await client.archiveCitation("lnk_example")
        #expect(citation.anchor == anchor)
        #expect(citation.version.id == 7)
        #expect(citation.now.exact == "b")
        #expect(try await client.setArchiveWorking("doc_example", working: true).said == "Done.")
        let requests = server.requests
        try #require(requests.count == 8)
        #expect(requests[0].query("q") == "a & b")
        #expect(requests[1].json?["add"] as? [[String: String]] == [["kind": "tag", "name": "Birds"]])
        #expect(requests[1].json?["remove"] as? [[String: String]] == [])
        #expect(requests[2].json?["to"] is NSNull)
        #expect(requests[3].json as? [String: String] == ["id": "doc_example", "to": "doc_other", "kind": "revises"])
        #expect(requests[4].json?["id"] as? String == "doc_other")
        #expect(requests[4].json?["to"] as? String == "doc_example")
        #expect(requests[4].json?["kind"] as? String == "cites")
        #expect(requests[4].json?["sha"] as? String == "abc")
        #expect((requests[4].json?["anchor"] as? [String: Any])?["start"] as? Int == 5)
        #expect((requests[4].json?["anchor"] as? [String: Any])?.count == 4)
        #expect(requests[5].json as? [String: String] == ["link": "lnk_example"])
        #expect(requests[6].query("link") == "lnk_example")
        #expect(requests[7].json?["id"] as? String == "doc_example")
        #expect(requests[7].json?["working"] as? Bool == true)
    }

    private func labelRow(_ id: String, labels: [(String, String)]) -> String {
        let json = labels.map { kind, name in
            #"{"kind":"\#(kind)","name":"\#(name)","by":"operator"}"#
        }.joined(separator: ",")
        return """
            {\(rowFields(id, "s1", title: "Field notes", path: "notes.md", day: 2)),
             "labels":[\(json)]}
            """
    }

    @Test func sendsAllArchiveRoutes() async throws {
        let server = StubServer { request in
            switch (request.method, request.path) {
            case ("GET", "/app/v1/archive"):
                .json(200, #"{"documents":[],"sections":[],"folders":{},"backup":{"at":null,"kept":0,"bytes":0}}"#)
            case ("GET", "/app/v1/archive/doc"):
                .json(200, Self.detail)
            case ("GET", "/app/v1/archive/versions"):
                .json(200, #"{"versions":[{"id":7,"sha":"abc","at":"2026-12-02T10:00:00Z","by":"operator","bytes":24,"added":1,"removed":0}]}"#)
            case ("GET", "/app/v1/archive/version"):
                .json(200, """
                    {"id":7,"sha":"abc","at":"2026-12-02T10:00:00Z","by":"operator","bytes":24,"added":1,"removed":0,
                     "path":"old/notes.md","text":"# Field notes","changes":"+ Field notes","first":false}
                    """)
            case ("POST", "/app/v1/archive/add"): .json(200, #"{"id":"doc_example"}"#)
            case ("POST", "/app/v1/archive/folder"): .json(200, #"{"added":2,"folders":[""]}"#)
            case ("POST", "/app/v1/archive/change"): .json(200, #"{"said":"Done."}"#)
            default: .json(404, "{}")
            }
        }
        let client = server.client
        let id = "doc_example"
        #expect(try await client.archive().documents.isEmpty)
        #expect(try await client.archiveDoc(id).document.id == id)
        #expect(try await client.archiveVersions(id).versions.map(\.id) == [7])
        #expect(try await client.archiveVersion(id, version: 7).changes == "+ Field notes")
        #expect(try await client.addToArchive("wisp", path: "a & b/notes.md").id == id)
        #expect(try await client.setArchiveFolder("wisp", folder: "", keep: true).folders == [""])
        #expect(try await client.setArchiveFolder("wisp", folder: "old", keep: false).added == 2)
        let actions: [ArchiveChange] = [.trash, .untrash, .delete, .moved(path: "new/notes.md")]
        for action in actions {
            #expect(try await client.changeArchiveDoc(id, action: action).said == "Done.")
        }

        let requests = server.requests
        try #require(requests.count == 11)
        #expect(requests.prefix(4).allSatisfy { $0.method == "GET" && $0.body.isEmpty })
        #expect(requests.dropFirst(4).allSatisfy { $0.method == "POST" })
        #expect(requests.map(\.path) == [
            "/app/v1/archive", "/app/v1/archive/doc", "/app/v1/archive/versions", "/app/v1/archive/version",
            "/app/v1/archive/add", "/app/v1/archive/folder", "/app/v1/archive/folder",
            "/app/v1/archive/change", "/app/v1/archive/change", "/app/v1/archive/change", "/app/v1/archive/change"
        ])
        #expect(requests[0].url.query == nil)
        #expect(requests[1...3].allSatisfy { $0.query("id") == id && $0.query("path") == nil })
        #expect(requests[3].query("n") == "7")
        #expect(requests[4].json as? [String: String] == ["instance": "wisp", "path": "a & b/notes.md"])
        for (request, folder, keep) in [(requests[5], "", true), (requests[6], "old", false)] {
            let body = try #require(request.json)
            #expect(body.count == 3)
            #expect(body["instance"] as? String == "wisp")
            #expect(body["folder"] as? String == folder)
            #expect(body["keep"] as? Bool == keep)
        }
        #expect(requests[7].json as? [String: String] == ["id": id, "action": "trash"])
        #expect(requests[8].json as? [String: String] == ["id": id, "action": "untrash"])
        #expect(requests[9].json as? [String: String] == ["id": id, "action": "delete"])
        #expect(requests[10].json as? [String: String] == ["id": id, "action": "moved", "path": "new/notes.md"])
    }

    @Test func downloadsArchiveToFileAndLeavesNoFileOnError() async throws {
        let bytes = Data([0x50, 0x4b, 0x03, 0x04])
        let server = StubServer { _ in .data(bytes) }
        let client = server.client
        let destination = FileManager.default.temporaryDirectory.appending(path: UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: destination) }

        try await client.downloadArchive(to: destination)
        #expect(try Data(contentsOf: destination) == bytes)
        try FileManager.default.removeItem(at: destination)

        server.setAnswer { _ in .json(404, #"{"error":{"code":"not_found","message":"Nothing here."}}"#) }
        let error = await #expect(throws: APIError.self) { try await client.downloadArchive(to: destination) }
        #expect(error?.status == 404)
        #expect(!FileManager.default.fileExists(atPath: destination.path))

        let requests = server.requests
        try #require(requests.count == 2)
        #expect(requests.allSatisfy {
            $0.method == "GET" && $0.path == "/app/v1/archive/export" && $0.timeout == 600
                && $0.header("Authorization") == server.credential.bearer
        })
    }

    @Test func readsWaitingTextAndSendsLeadActions() async throws {
        let server = StubServer { request in
            switch (request.method, request.path) {
            case ("GET", "/app/v1/archive/waiting"):
                .json(200, """
                    {"id":"p1","at":"2026-12-03T10:00:00Z","why":"The text is too large.","reason":"long",
                     "text":"Waiting text","now":"Current text","sha":"abc","cut":true,"can_accept":false,"taken":"Merged text"}
                    """)
            case ("POST", "/app/v1/archive/change"): .json(200, #"{"said":"Done."}"#)
            default: .json(404, "{}")
            }
        }
        let client = server.client
        let id = "doc_example"
        let waiting = try await client.archiveWaiting(id, waiting: "p1")
        #expect(waiting.id == "p1")
        #expect(waiting.at == SHAFTJSON.parseStamp("2026-12-03T10:00:00Z"))
        #expect(waiting.why == "The text is too large.")
        #expect(waiting.text == "Waiting text")
        #expect(waiting.now == "Current text")
        #expect(waiting.sha == "abc")
        #expect(waiting.reason == "long")
        #expect(waiting.cut)
        #expect(!waiting.canAccept)
        #expect(waiting.taken == "Merged text")
        #expect(try await client.changeArchiveDoc(id, action: .lead, sha: "detail-sha").said == "Done.")
        #expect(try await client.changeArchiveDoc(id, action: .release).said == "Done.")
        #expect(try await client.changeArchiveDoc(id, action: .accept(waiting: waiting.id), sha: waiting.sha).said == "Done.")
        #expect(try await client.changeArchiveDoc(id, action: .discard(waiting: waiting.id)).said == "Done.")

        let requests = server.requests
        try #require(requests.count == 5)
        #expect(requests[0].method == "GET" && requests[0].body.isEmpty)
        #expect(requests[0].query("id") == id && requests[0].query("waiting") == "p1")
        #expect(requests[1].json as? [String: String] == ["id": id, "action": "lead", "sha": "detail-sha"])
        #expect(requests[2].json as? [String: String] == ["id": id, "action": "release"])
        #expect(requests[3].json as? [String: String] == ["id": id, "action": "accept", "waiting": "p1", "sha": "abc"])
        #expect(requests[4].json as? [String: String] == ["id": id, "action": "discard", "waiting": "p1"])
    }

    @Test func decodesOptionalSharingFields() throws {
        struct Fixture: Decodable {
            let listing: DocumentArchive
            let access: AccessResponse
            let waiting: ArchivedWaitingTextDetail
        }
        let url = try #require(Bundle.module.url(forResource: "archive-sharing", withExtension: "json", subdirectory: "Fixtures"))
        let data = try Data(contentsOf: url)
        let sample = try SHAFTJSON.decoder().decode(Fixture.self, from: data)
        #expect(sample.listing.canShare == true)
        #expect(sample.listing.readers?.first?.level == .read)
        #expect(sample.listing.sections.first?.own == false)
        #expect(sample.listing.sections.first?.instance == "example-source")
        #expect(sample.listing.sections.first?.readers?.map(\.via) == ["all", "section"])
        #expect(sample.access.archive?.sections.first?.level == .propose)
        #expect(sample.access.archive?.sections.first?.keeps == ["", "notes"])
        #expect(sample.access.archive?.all == nil)
        #expect(sample.waiting.by == "example-writer")
        let object = try #require(JSONSerialization.jsonObject(with: data) as? [String: Any])
        let waitingJSON = try #require(object["waiting"])
        let waitingRow = try SHAFTJSON.decoder().decode(ArchivedWaitingText.self,
                                                       from: JSONSerialization.data(withJSONObject: waitingJSON))
        #expect(waitingRow.by == "example-writer")

        let old = try decode(DocumentArchive.self, """
            {"sections":[{"id":"sec_reference","title":"Reference"}],"documents":[],"folders":{},
             "backup":{"at":null,"kept":0,"bytes":0}}
            """)
        #expect(old.canShare == nil)
        #expect(old.readers == nil)
        #expect(old.sections.first?.own == nil)
        #expect(old.sections.first?.readers == nil)
        let oldAccess = try decode(ArchiveAccess.self, """
            {"all":null,"sections":[{"id":"sec_reference","title":"Reference","level":null}]}
            """)
        #expect(oldAccess.sections.first?.keeps == nil)

        var access = try #require(object["access"] as? [String: Any])
        for archive in [nil, NSNull()] as [NSNull?] {
            access["archive"] = archive
            let answer = try SHAFTJSON.decoder().decode(AccessResponse.self, from: JSONSerialization.data(withJSONObject: access))
            #expect(answer.archive == nil)
        }
        let waiting = try decode(ArchivedWaitingText.self, """
            {"id":"waiting_example","at":"2027-01-02T09:00:00Z","why":"Waiting"}
            """)
        #expect(waiting.by == nil)
        let ownText = try decode(ArchivedWaitingText.self, """
            {"id":"waiting_example","at":"2027-01-02T09:00:00Z","why":"Waiting","by":""}
            """)
        #expect(ownText.by == "")
    }

    @Test func sendsSectionChangesAndArchiveGrantBodies() async throws {
        let server = StubServer { request in
            if request.path == "/app/v1/archive/section" {
                return .json(200, request.json?["delete"] as? Bool == true
                    ? #"{"said":"The section is gone."}"# : #"{"id":"sec_reference"}"#)
            }
            return .json(200, """
                {"instance":"example","browser":{"run":false},"web_search":false,"telegram":false,
                 "mail":[],"calendar":[],"drive":[],"chat":[],"google_accounts":[]}
                """)
        }
        let client = server.client
        #expect(try await client.saveArchiveSection(title: "Reference").id == "sec_reference")
        _ = try await client.saveArchiveSection(id: "sec_reference", title: "Later")
        _ = try await client.deleteArchiveSection("sec_reference")
        let grants: [(String?, ArchiveLevel?)] = [
            ("sec_reference", .read), (nil, .write), ("sec_reference", nil), (nil, nil)
        ]
        for (section, level) in grants {
            _ = try await client.grantAccess("example", .archive(section: section, level: level))
        }
        _ = try await client.grantAccess("example", .archive(section: nil, level: .read, everything: true))
        let requests = server.requests
        #expect(requests.map(\.method) == Array(repeating: "POST", count: 8))
        #expect(requests.map(\.path) == Array(repeating: "/app/v1/archive/section", count: 3)
                + Array(repeating: "/app/v1/access/example", count: 5))
        let bodies: [[String: Any]] = [
            ["title": "Reference"],
            ["id": "sec_reference", "title": "Later"],
            ["id": "sec_reference", "delete": true],
            ["grant": "archive", "action": "grant", "what": "sec_reference", "level": "read"],
            ["grant": "archive", "action": "grant", "all": true, "level": "write"],
            ["grant": "archive", "action": "revoke", "what": "sec_reference"],
            ["grant": "archive", "action": "revoke", "all": true],
            ["grant": "archive", "action": "grant", "all": true, "level": "read", "everything": true],
        ]
        for (request, body) in zip(requests, bodies) {
            #expect(NSDictionary(dictionary: request.json ?? [:]) == NSDictionary(dictionary: body))
        }
    }

    @Test func changedMoveFetchesAnotherPreviewAndWaitsForConfirmation() async throws {
        let old = try decode(ArchiveMovePreview.self, """
            {"title":"Field notes","section":"sec_reference","to":"Reference","token":"old",
             "gains":[],"loses":[],"changes":[],"keeps_file":null}
            """)
        let server = StubServer { request in
            guard request.path == "/app/v1/archive/move" else { return .json(404, "{}") }
            if request.method == "GET" {
                return .json(200, """
                    {"title":"Field notes","section":"sec_reference","to":"Reference","token":"fresh",
                     "gains":[{"instance":"example","level":"propose"}],"loses":[],"changes":[],
                     "stays":[{"instance":"other","level":"read"}],"keeps_file":"example-writer"}
                    """)
            }
            if request.json?["token"] as? String == "old" {
                return .json(409, #"{"error":{"code":"changed","message":"Who sees it changed."}}"#)
            }
            return .json(200, #"{"said":"Moved."}"#)
        }
        let client = server.client
        let fresh = try #require(try await client.confirmArchiveMove("doc_example", preview: old))
        #expect(fresh.gains.first?.level == .propose)
        #expect(fresh.keepsFile == "example-writer")
        #expect(fresh.stays?.map(\.instance) == ["other"])
        #expect(old.stays == nil)
        #expect(server.requests.map(\.method) == ["POST", "GET"])
        #expect(server.requests.last?.query("section") == "sec_reference")
        #expect(server.requests.last?.query("id") == "doc_example")
        #expect(try await client.confirmArchiveMove("doc_example", preview: fresh) == nil)
        #expect(server.requests.map(\.method) == ["POST", "GET", "POST"])
        #expect(server.requests[0].json as? [String: String] ==
                ["id": "doc_example", "section": "sec_reference", "token": "old"])
        #expect(server.requests[2].json as? [String: String] ==
                ["id": "doc_example", "section": "sec_reference", "token": "fresh"])
    }

    @Test func demoMoveTokenTracksOnlyTheDocumentAndItsSections() async throws {
        let run = DemoServer.start(replyNow: { Date() })
        defer { DemoServer.finish(run.id) }
        let client = APIClient(credential: .init(baseURL: DemoServer.baseURL, device: "demo", secret: "demo",
                                                 name: "demo", login: "demo"), session: run.session)
        let listing = try await client.archive()
        let document = try #require(listing.documents.first)
        let destination = try #require(listing.sections.first { $0.id != document.section })
        let roster = try await client.instances()
        guard case .value(let instances, _) = roster else {
            Issue.record("Expected a full instance list")
            return
        }
        let reader = try #require(instances.instances.first { $0.name != document.instance }?.name)
        let preview = try await client.archiveMovePreview(document.id, section: destination.id)

        let other = try await client.saveArchiveSection(title: "Example")
        _ = try await client.grantAccess(reader, .archive(section: other.id, level: .write))
        _ = try await client.saveArchiveSection(id: other.id, title: "Another section")
        _ = try await client.deleteArchiveSection(other.id)
        _ = try await client.grantAccess(reader, .archive(section: other.id, level: nil))
        #expect(try await client.archiveMovePreview(document.id, section: destination.id).token == preview.token)

        _ = try await client.saveArchiveSection(id: document.section, title: "Renamed source")
        let renamedSource = try #require(try await client.confirmArchiveMove(document.id, preview: preview))
        _ = try await client.saveArchiveSection(id: destination.id, title: "Renamed destination")
        let renamedDestination = try #require(try await client.confirmArchiveMove(document.id, preview: renamedSource))

        _ = try await client.grantAccess(reader, .archive(section: document.section, level: .read))
        let losesReader = try #require(try await client.confirmArchiveMove(document.id, preview: renamedDestination))
        #expect(losesReader.loses.map(\.instance) == [reader])
        _ = try await client.grantAccess(reader, .archive(section: destination.id, level: .write))
        let changesLevel = try #require(try await client.confirmArchiveMove(document.id, preview: losesReader))
        #expect(changesLevel.changes.first?.level == .write)

        _ = try await client.renameDoc(document.instance, path: document.path, title: "Renamed document")
        let renamedDocument = try #require(try await client.confirmArchiveMove(document.id, preview: changesLevel))
        #expect(renamedDocument.title == "Renamed document")
        #expect(try await client.confirmArchiveMove(document.id, preview: renamedDocument) == nil)
    }

    @Test func demoShowsWhoSeesKeptFolders() async throws {
        let run = DemoServer.start(replyNow: { Date() })
        defer { DemoServer.finish(run.id) }
        let client = APIClient(credential: .init(baseURL: DemoServer.baseURL, device: "demo", secret: "demo",
                                                 name: "demo", login: "demo"), session: run.session)
        let listing = try await client.archive()
        let section = try #require(listing.sections.first { $0.instance != nil })
        let owner = try #require(section.instance)
        let roster = try await client.instances()
        guard case .value(let instances, _) = roster else {
            Issue.record("Expected a full instance list")
            return
        }
        let reader = try #require(instances.instances.first { $0.name != owner }?.name)
        _ = try await client.setArchiveFolder(owner, folder: "", keep: true)
        _ = try await client.grantAccess(owner, .archive(section: nil, level: .write))
        let access = try await client.grantAccess(reader, .archive(section: section.id, level: .read))
        #expect(access.archive?.sections.first { $0.id == section.id }?.keeps == [""])
        #expect(try await client.archive().folders[owner] == [""])
        let membership = try #require(try await client.docs(owner).archive)
        #expect(membership.folders == [""])
        #expect(membership.readers == [ArchiveReader(instance: reader, level: .read, via: "section")])
    }

    @Test func olderServerMembershipAndSharingStillDecode() throws {
        let membership = try decode(DocumentArchiveMembership.self, """
            {"docs":{"here.md":"d1"},"folders":["kept"]}
            """)
        #expect(membership.byItself == nil)
        #expect(membership.leftOut == nil)
        #expect(membership.standing(of: "here.md") == .inArchive)
        #expect(membership.standing(of: "elsewhere.md") == .notKept)
        #expect(membership.folderEnters("kept/sub"))
        #expect(!membership.folderEnters("kept-other"))
        let archive = try decode(DocumentArchive.self, """
            {"documents":[],"sections":[{"id":"s1","title":"Notes"}],"folders":{},
             "backup":{"kept":0,"bytes":0},"readers":[{"instance":"example","level":"read"}]}
            """)
        #expect(archive.canLeaveOut == nil)
        #expect(archive.sections.first?.private == nil)
        #expect(archive.readers?.first?.everything == nil)
        let access = try decode(ArchiveAccess.self, """
            {"all":"read","sections":[{"id":"s1","title":"Notes","keeps":[""]}]}
            """)
        #expect(access.all == .read)
        #expect(access.everything == nil)
        #expect(access.covers == nil)
        #expect(access.sections.first?.private == nil)
    }

    @Test func nearestFolderWinsAndASingleDocumentCanStayOut() throws {
        let membership = try decode(DocumentArchiveMembership.self, """
            {"by_itself":true,"docs":{"a/kept.md":"d1"},"folders":["a/b"],
             "left_out":[{"kind":"folder","path":"a"},{"kind":"folder","path":"a/b/c"},
                         {"kind":"document","path":"a/b/skip.md"},{"kind":"document","path":"a/kept.md"}]}
            """)
        #expect(membership.folderEnters(""))
        #expect(!membership.folderEnters("a"))
        #expect(membership.folderEnters("a/b/inside"))
        #expect(!membership.folderEnters("a/b/c/inside"))
        #expect(membership.standing(of: "a/kept.md") == .inArchive)
        #expect(membership.standing(of: "a/wait.md") == .folderLeftOut)
        #expect(membership.standing(of: "a/b/skip.md") == .documentLeftOut)
        #expect(membership.standing(of: "a/b/go.md") == .entersByItself)
        #expect(membership.standing(of: "ab/go.md") == .entersByItself)

        let root = try decode(DocumentArchiveMembership.self, """
            {"by_itself":true,"docs":{},"folders":["one"],"left_out":[{"kind":"folder","path":""}]}
            """)
        #expect(!root.folderEnters(""))
        #expect(root.standing(of: "root.md") == .folderLeftOut)
        #expect(root.folderEnters("one"))
    }

    @Test func fillingTellsWhatIsGoingOnUntilLittleIsLeft() throws {
        func filling(archived: Int, entering: Int, sorting: Int, minutes: String = "90") throws -> ArchiveIntake.Filling? {
            try decode(ArchiveIntake.self, """
                {"on":true,"instances":[{"instance":"wisp","documents":2000,"archived":\(archived),"waiting":\(entering),
                 "enters":true,"out":[],"left_out":[]}],"sorting":{"documents":\(archived),"waiting":\(sorting),"minutes":\(minutes),"held":[]}}
                """).filling
        }
        #expect(try filling(archived: 0, entering: 3, sorting: 0) == .init(step: .entering, done: 0, total: 3, minutes: nil))
        #expect(try filling(archived: 200, entering: 800, sorting: 200) == .init(step: .entering, done: 200, total: 1000, minutes: nil))
        #expect(try filling(archived: 1000, entering: 1, sorting: 700) == .init(step: .sorting, done: 300, total: 1000, minutes: 90))
        #expect(try filling(archived: 1000, entering: 0, sorting: 700, minutes: "null")?.minutes == nil)
        #expect(try filling(archived: 1000, entering: 2, sorting: 20) == nil)
    }

    @Test func intakeDecodesReasonsAndMutationCount() throws {
        let intake = try decode(ArchiveIntake.self, """
            {"on":true,"low_space":true,"trashed":1,"instances":[{"instance":"example","documents":4,"archived":0,"waiting":1,
              "enters":false,"left_out":[{"kind":"folder","path":""}],"out":[
               {"path":"one.md","title":"One","why":"future_reason","text":null},
               {"path":"two.md","title":"Two","why":"failed","text":"Could not read the file."},
               {"path":"three.md","title":"Three","why":"doubt","text":null,"of":"trash"},
               {"path":"four.md","title":"Four","why":"doubt","text":null,"of":"moved"},
               {"path":"caffè.md","title":"caffè.md","why":"name","text":null}]}]}
            """)
        let instance = try #require(intake.instances.first)
        #expect(intake.on)
        #expect(intake.trashed == 1)
        #expect(!instance.enters)
        #expect(instance.waiting == 1)
        #expect(instance.leftOut.first?.kind == .folder)
        #expect(instance.out.map(\.why) == [.unknown, .failed, .doubt, .doubt, .name])
        #expect(instance.out[1].text == "Could not read the file.")
        #expect(instance.out.filter { $0.why == .doubt }.map(\.of) == [.trash, .moved])
        #expect(intake.lowSpace == true)
    }

    @Test func demoUpdatesIntakeAndWholeArchiveGrant() async throws {
        let run = DemoServer.start(replyNow: { Date() })
        defer { DemoServer.finish(run.id) }
        let client = APIClient(credential: .init(baseURL: DemoServer.baseURL, device: "demo", secret: "demo",
                                                 name: "demo", login: "demo"), session: run.session)
        let listing = try await client.archive()
        #expect(listing.canLeaveOut == true)
        let document = try #require(listing.documents.first)
        let section = try #require(listing.sections.first { $0.id == document.section })
        #expect(section.private == true)
        let instance = document.instance
        let reader = try #require(try await client.archiveIntake().instances.first { $0.instance != instance }?.instance)
        let kept = try await client.grantAccess(reader, .archive(section: nil, level: .read))
        #expect(kept.archive?.everything == false)
        #expect(try await client.archive().sections.first { $0.id == section.id }?.readers?.isEmpty == true)
        let all = try await client.grantAccess(reader, .archive(section: nil, level: .read, everything: true))
        #expect(all.archive?.everything == true)
        #expect(all.archive?.covers?.contains { $0.instance == instance && $0.documents == 1 } == true)
        #expect(try await client.archive().readers?.first { $0.instance == reader }?.everything == true)
        #expect(try await client.archive().sections.first { $0.id == section.id }?.readers?.first?.instance == reader)

        let leftOut = try await client.leaveOutOfArchive(instance: instance, kind: .folder, path: "", out: true, trash: true)
        #expect(leftOut.trashed == 1)
        #expect(leftOut.instances.first { $0.instance == instance }?.out.first?.why == .trash)
        #expect(try await client.docs(instance).archive?.folderEnters("") == false)
        let letIn = try await client.leaveOutOfArchive(instance: instance, kind: .folder, path: "", out: false, trash: false)
        #expect(letIn.instances.first { $0.instance == instance }?.enters == true)
    }

    private func decode<T: Decodable>(_ type: T.Type, _ json: String) throws -> T {
        try SHAFTJSON.decoder().decode(type, from: Data(json.utf8))
    }

    private func row(_ id: String, _ section: String, title: String, path: String, day: Int,
                     file: String = "there", trashed: Bool = false) -> String {
        "{\(rowFields(id, section, title: title, path: path, day: day, file: file))"
            + (trashed ? #","trashed":"2026-12-06T10:00:00Z""# : "") + "}"
    }

    private func rowFields(_ id: String, _ section: String, title: String, path: String, day: Int,
                           file: String = "there") -> String {
        """
        "id":"\(id)","section":"\(section)","title":"\(title)","path":"\(path)","file":"\(file)","instance":"wisp",
        "added":"2026-12-01T10:00:00Z","at":"2026-12-0\(day)T10:00:00Z","by":"operator",
        "sha":"abc","bytes":42,"versions":1,"open_comments":0,"unknown":{"value":true}
        """
    }
}
