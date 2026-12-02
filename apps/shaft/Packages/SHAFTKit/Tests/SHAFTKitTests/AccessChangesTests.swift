import Foundation
import Testing
@testable import SHAFTKit

struct AccessChangesTests {
    private let alias = "work"

    private func access(mail: String = "[]", calendar: String = "[]", drive: String = "[]") throws -> AccessResponse {
        try SHAFTJSON.decoder().decode(AccessResponse.self, from: Data("""
            {"instance":"example","browser":{"run":false},"web_search":false,"telegram":false,
             "mail":\(mail),"calendar":\(calendar),"drive":\(drive),"chat":[],"google_accounts":[]}
            """.utf8))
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
}
