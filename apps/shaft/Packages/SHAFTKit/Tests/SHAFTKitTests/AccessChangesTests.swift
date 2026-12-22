import Foundation
import Testing
@testable import SHAFTKit

struct AccessChangesTests {
    private let alias = "work"

    private func access(mail: String = "[]", calendar: String = "[]", drive: String = "[]", chat: String = "[]",
                        meetings: String = "[]") throws -> AccessResponse {
        try SHAFTJSON.decoder().decode(AccessResponse.self, from: Data("""
            {"instance":"example","browser":{"run":false},"web_search":false,"telegram":false,
             "mail":\(mail),"calendar":\(calendar),"drive":\(drive),"chat":\(chat),"meetings":\(meetings),
             "google_accounts":[]}
            """.utf8))
    }

    @Test func messengerAllAndIndividualGrantsChangeIndependently() {
        let signal = AccessResponse.Messenger(app: "signal", name: "Signal", state: "ready", all: true,
                                              chats: [.init(id: "book", name: "Book club")])
        #expect(AccessChanges.messenger(app: signal, on: false) == [.messenger(app: "signal", action: "revoke")])
        #expect(AccessChanges.messenger(app: signal, on: true).isEmpty)
        #expect(AccessChanges.messenger(app: signal, id: "book", on: false) ==
                [.messenger(app: "signal", id: "book", action: "revoke")])
        #expect(AccessChanges.messenger(app: signal, id: "book", on: true).isEmpty)
        #expect(AccessChanges.messenger(app: signal, id: "lee", on: true) == [.messenger(app: "signal", id: "lee")])
    }

    @Test func appleRemindersAllAndIndividualListsChangeIndependently() {
        let reminders = AppleRemindersAccess(
            state: "ready",
            all: true,
            lists: [
                .init(id: "shop", name: "Shopping", account: "iCloud", writable: true, granted: true, present: true),
                .init(id: "work", name: "Work", account: "Work", writable: true, granted: false, present: true),
                .init(id: "gone", name: "Old", account: "iCloud", writable: true, granted: true, present: false),
            ]
        )
        #expect(AccessChanges.appleReminders(reminders, on: false) == [.appleRemindersAll(action: "revoke")])
        #expect(AccessChanges.appleReminders(reminders, on: true).isEmpty)
        #expect(AccessChanges.appleReminders(reminders, id: "shop", on: false) ==
                [.appleReminders(id: "shop", action: "revoke")])
        #expect(AccessChanges.appleReminders(reminders, id: "shop", on: true).isEmpty)
        #expect(AccessChanges.appleReminders(reminders, id: "work", on: true) == [.appleReminders(id: "work")])
        #expect(AccessChanges.appleReminders(reminders, id: "work", on: false).isEmpty)
        #expect(AccessChanges.appleReminders(reminders, id: "gone", on: false) ==
                [.appleReminders(id: "gone", action: "revoke")])
    }

    @Test func accountsKeepAnAliasThatStillHoldsAGrantAfterSigningOut() throws {
        var current = try access(chat: #"[{"account":"gone"}]"#, meetings: #"[{"account":"work"}]"#)
        current.googleAccounts = [AccessResponse.GoogleAccount(alias: "work", address: "me@work.example", scopes: [])]
        #expect(AccessChanges.accounts(current: current).map(\.alias) == ["work", "gone"])
        #expect(AccessChanges.accounts(current: current).last?.address == "")
    }

    @Test func summaryIsEmptyWhenTheAccountGrantsNothingEvenIfAnotherDoes() throws {
        let current = try access(mail: #"[{"account":"personal","label":"*","draft":true}]"#,
                                 drive: #"[{"account":"personal","reach":"all"}]"#,
                                 chat: #"[{"account":"personal"}]"#, meetings: #"[{"account":"personal"}]"#)
        #expect(AccessChanges.summary(alias: alias, current: current).isEmpty)
        #expect(AccessChanges.summary(alias: "personal", current: current) == [
            "Whole mailbox + drafts", "Drive: also shared files", "Google Chat", "Meetings"
        ])
    }

    @Test func chatDraftsGrantReadingTooAndTheirRevokeKeepsIt() throws {
        let none = try access()
        #expect(AccessChanges.chatDrafts(alias: alias, on: true, current: none) ==
                [.chat(alias: alias, writable: true)])
        let reading = try access(chat: #"[{"account":"work","send":false}]"#)
        #expect(!AccessChanges.chatDraftsOn(alias: alias, current: reading))
        #expect(AccessChanges.chatDrafts(alias: alias, on: false, current: reading).isEmpty)
        let drafts = try access(chat: #"[{"account":"work","send":true}]"#)
        #expect(AccessChanges.chatDraftsOn(alias: alias, current: drafts))
        #expect(AccessChanges.chatDrafts(alias: alias, on: true, current: drafts).isEmpty)
        #expect(AccessChanges.chatDrafts(alias: alias, on: false, current: drafts) ==
                [.chat(alias: alias, action: "revoke", writable: true)])
        #expect(AccessChanges.summary(alias: alias, current: drafts) == ["Google Chat + drafts"])
        // a server before drafts says nothing of send: reading only
        let older = try access(chat: #"[{"account":"work"}]"#)
        #expect(!AccessChanges.chatDraftsOn(alias: alias, current: older))
        let body = try JSONSerialization.jsonObject(with: JSONEncoder().encode(AccessGrant.chat(alias: alias,
                                                                                                writable: true)))
        #expect((body as? [String: Any])?["writable"] as? Bool == true)
    }

    @Test func chatSigningChangesIndependentlyOfDrafts() throws {
        let off = try access(chat: #"[{"account":"work","send":true,"signed":false}]"#)
        #expect(!AccessChanges.chatSignedOn(alias: alias, current: off))
        #expect(AccessChanges.chatSigned(alias: alias, on: false, current: off).isEmpty)
        #expect(AccessChanges.chatSigned(alias: alias, on: true, current: off) == [.chatSigned(alias: alias)])
        let on = try access(chat: #"[{"account":"work","send":true,"signed":true}]"#)
        #expect(AccessChanges.chatSignedOn(alias: alias, current: on))
        #expect(AccessChanges.chatSigned(alias: alias, on: true, current: on).isEmpty)
        #expect(AccessChanges.chatSigned(alias: alias, on: false, current: on) ==
                [.chatSigned(alias: alias, action: "revoke")])
        let old = try access(chat: #"[{"account":"work","send":true}]"#)
        #expect(old.chat.first?.signed == nil)
        #expect(!AccessChanges.chatSignedOn(alias: alias, current: old))
    }

    @Test func summaryCountsLabelsAndCalendarsOfThatAccountOnly() throws {
        let current = try access(
            mail: #"[{"account":"work","label":"Receipts","draft":false},{"account":"work","label":"Travel","draft":false},{"account":"personal","label":"Kids","draft":true}]"#,
            calendar: #"[{"account":"work","calendar":"a","name":"A","write":false},{"account":"work","calendar":"b","name":"B","write":true}]"#,
            drive: #"[{"account":"work","reach":"own"}]"#)
        #expect(AccessChanges.summary(alias: alias, current: current) == [
            "Mail: 2 labels", "2 calendars (can change events)", "Drive: its own files"
        ])
        let one = try access(mail: #"[{"account":"work","label":"Receipts","draft":true}]"#,
                             calendar: #"[{"account":"work","calendar":"a","name":"A","write":false}]"#)
        #expect(AccessChanges.summary(alias: alias, current: one) == ["Mail: 1 label + drafts", "1 calendar"])
    }

    @Test func offToLabelsNeedsNoGrantUntilALabelIsPicked() throws {
        let current = try access()
        #expect(AccessChanges.mailMode(alias: alias, current: current) == .off)
        #expect(AccessChanges.mailMode(alias: alias, to: .labels, current: current).isEmpty)
        #expect(AccessChanges.mailMode(alias: alias, to: .all, current: current) == [
            AccessGrant(grant: "mail", alias: alias, all: true)
        ])
    }

    @Test func labelsToWholeMailboxGrantsBeforeRevokingAndCarriesDrafts() throws {
        let current = try access(mail: """
            [{"account":"work","label":"Receipts","draft":true},
             {"account":"personal","label":"Assistant","draft":true},
             {"account":"work","label":"Travel","draft":false}]
            """)
        #expect(AccessChanges.mailMode(alias: alias, current: current) == .labels)
        #expect(AccessChanges.mailMode(alias: alias, to: .all, current: current) == [
            AccessGrant(grant: "mail", alias: alias, all: true, writable: true),
            AccessGrant(grant: "mail", action: "revoke", alias: alias, what: "Receipts"),
            AccessGrant(grant: "mail", action: "revoke", alias: alias, what: "Travel")
        ])
        #expect(AccessChanges.mailMode(alias: alias, to: .off, current: current) == [
            AccessGrant(grant: "mail", action: "revoke", alias: alias, what: "Receipts"),
            AccessGrant(grant: "mail", action: "revoke", alias: alias, what: "Travel")
        ])
    }

    @Test func leavingWholeMailboxRevokesItIncludingDrafts() throws {
        let current = try access(mail: #"[{"account":"work","label":"*","all":true,"draft":true}]"#)
        let revoke = AccessGrant(grant: "mail", action: "revoke", alias: alias, all: true)
        #expect(AccessChanges.mailMode(alias: alias, current: current) == .all)
        #expect(AccessChanges.mailMode(alias: alias, to: .labels, current: current) == [revoke])
        #expect(AccessChanges.mailMode(alias: alias, to: .off, current: current) == [revoke])
        #expect(AccessChanges.mailMode(alias: alias, to: .all, current: current).isEmpty)
    }

    @Test func draftsChangeOnlyGrantsThatNeedUpdating() throws {
        let current = try access(mail: """
            [{"account":"work","label":"*","draft":true},
             {"account":"work","label":"Receipts","draft":false},
             {"account":"work","label":"Travel","draft":true},
             {"account":"work","label":"Assistant","draft":false},
             {"account":"personal","label":"Travel","draft":true}]
            """)
        #expect(AccessChanges.mailDraftsOn(alias: alias, current: current))
        #expect(AccessChanges.mailDrafts(alias: alias, on: true, current: current) == [
            AccessGrant(grant: "mail", alias: alias, what: "Receipts", writable: true),
            AccessGrant(grant: "mail", alias: alias, what: "Assistant", writable: true)
        ])
        #expect(AccessChanges.mailDrafts(alias: alias, on: false, current: current) == [
            AccessGrant(grant: "mail", action: "revoke", alias: alias, all: true, writable: true),
            AccessGrant(grant: "mail", action: "revoke", alias: alias, what: "Travel", writable: true)
        ])
        let whole = try access(mail: #"[{"account":"work","label":"*","all":true,"draft":false}]"#)
        #expect(AccessChanges.mailDrafts(alias: alias, on: true, current: whole) == [
            AccessGrant(grant: "mail", alias: alias, all: true, writable: true)
        ])
    }

    @Test func newLabelInheritsDraftsAndRemovingLabelRevokesReadingToo() throws {
        let current = try access(mail: #"[{"account":"work","label":"Receipts","draft":true}]"#)
        let empty = try access()
        let writable = AccessGrant(grant: "mail", alias: alias, what: "Travel", writable: true)
        #expect(AccessChanges.mailLabel(alias: alias, label: "Travel", on: true, current: current) == [writable])
        #expect(AccessChanges.mailLabel(alias: alias, label: "Travel", on: true, current: empty,
                                        writableWhenEmpty: true) == [writable])
        #expect(AccessChanges.mailLabel(alias: alias, label: "Travel", on: true, current: empty) == [
            AccessGrant(grant: "mail", alias: alias, what: "Travel")
        ])
        #expect(AccessChanges.mailLabel(alias: alias, label: "Receipts", on: false, current: current) == [
            AccessGrant(grant: "mail", action: "revoke", alias: alias, what: "Receipts")
        ])
    }

    @Test func calendarWriteUpgradeAndDowngradeKeepReadAccess() throws {
        let read = try access(calendar: #"[{"account":"work","calendar":"team","name":"Team","write":false}]"#)
        let write = try access(calendar: #"[{"account":"work","calendar":"team","name":"Team","write":true}]"#)
        let empty = try access()
        #expect(AccessChanges.calendar(alias: alias, id: "team", on: true, writable: false, current: empty) == [
            AccessGrant(grant: "calendar", alias: alias, what: "team")
        ])
        #expect(AccessChanges.calendar(alias: alias, id: "team", on: true, writable: true, current: read) == [
            AccessGrant(grant: "calendar", alias: alias, what: "team", writable: true)
        ])
        #expect(AccessChanges.calendar(alias: alias, id: "team", on: true, writable: false, current: write) == [
            AccessGrant(grant: "calendar", action: "revoke", alias: alias, what: "team", writable: true)
        ])
        #expect(AccessChanges.calendar(alias: alias, id: "team", on: false, writable: false, current: write) == [
            AccessGrant(grant: "calendar", action: "revoke", alias: alias, what: "team")
        ])
        #expect(AccessChanges.calendar(alias: alias, id: "team", on: true, writable: true, current: write).isEmpty)
    }

    @Test func driveGrantReplacesReachAndOffRevokes() throws {
        let off = try access()
        let own = try access(drive: #"[{"account":"work","reach":"own"}]"#)
        let all = try access(drive: #"[{"account":"work","reach":"all"}]"#)
        let grant = AccessGrant(grant: "drive", alias: alias)
        let revoke = AccessGrant(grant: "drive", action: "revoke", alias: alias)
        #expect(AccessChanges.drive(alias: alias, reach: .own, current: off) == [grant])
        #expect(AccessChanges.drive(alias: alias, reach: .all, current: own) == [
            AccessGrant(grant: "drive", alias: alias, all: true)
        ])
        #expect(AccessChanges.drive(alias: alias, reach: .own, current: all) == [grant])
        #expect(AccessChanges.drive(alias: alias, reach: .off, current: own) == [revoke])
        #expect(AccessChanges.drive(alias: alias, reach: .off, current: all) == [revoke])
        #expect(AccessChanges.drive(alias: alias, reach: .off, current: off).isEmpty)
    }

    @Test func decodingMailAcceptsNewAndLegacyRows() throws {
        let current = try access(mail: """
            [{"account":"work","label":"*","all":true,"draft":false},
             {"account":"work","label":"Receipts","all":false,"draft":true},
             {"account":"personal","label":"*","draft":false},
             {"account":"personal","label":"Receipts","draft":false}]
            """)
        #expect(current.mail.map(\.all) == [true, false, nil, nil])
        #expect(current.mail.map(\.isWholeMailbox) == [true, false, true, false])
        #expect(AccessChanges.mailMode(alias: "personal", current: current) == .all)
    }

    @Test func wholeMailboxEncodesAllAndOmitsWhat() throws {
        let grant = try SHAFTJSON.encoder().encode(AccessGrant.mailAll(alias: alias))
        let revoke = try SHAFTJSON.encoder().encode(AccessGrant.mailAll(alias: alias, action: "revoke", writable: true))
        let grantBody = try #require(JSONSerialization.jsonObject(with: grant) as? NSDictionary)
        let revokeBody = try #require(JSONSerialization.jsonObject(with: revoke) as? NSDictionary)
        #expect(grantBody == NSDictionary(dictionary: ["grant": "mail", "action": "grant", "alias": alias, "all": true]))
        #expect(revokeBody == NSDictionary(dictionary: [
            "grant": "mail", "action": "revoke", "alias": alias, "all": true, "writable": true
        ]))
    }

    @Test func mailWatchDecodesSelectionsAndDefaultsToEveryReadableLabel() throws {
        let data = try DecodingTests.fixture("access")
        let decoder = SHAFTJSON.decoder()
        #expect(try decoder.decode(AccessResponse.self, from: data).mailWatch == [])
        #expect(try (access().mailWatch ?? []).isEmpty)

        var body = try #require(JSONSerialization.jsonObject(with: data) as? [String: Any])
        body["mail_watch"] = [["account": alias, "label": "Receipts"]]
        let selected = try decoder.decode(AccessResponse.self, from: JSONSerialization.data(withJSONObject: body))
        #expect(selected.mailWatch?.map(\.account) == [alias])
        #expect(selected.mailWatch?.map(\.label) == ["Receipts"])
    }

    @Test func mailWatchEncodesLabelChangesAndAccountReset() throws {
        let encoder = SHAFTJSON.encoder()
        for action in ["grant", "revoke"] {
            let data = try encoder.encode(AccessGrant.mailWatch(alias: alias, label: "Receipts", action: action))
            let body = try #require(JSONSerialization.jsonObject(with: data) as? NSDictionary)
            #expect(body == NSDictionary(dictionary: [
                "grant": "mail_watch", "action": action, "alias": alias, "what": "Receipts"
            ]))
        }
        let data = try encoder.encode(AccessGrant.mailWatch(alias: alias, action: "revoke"))
        let body = try #require(JSONSerialization.jsonObject(with: data) as? NSDictionary)
        #expect(body == NSDictionary(dictionary: ["grant": "mail_watch", "action": "revoke", "alias": alias]))
    }
}
