import Foundation
@testable import SHAFTKit
import Testing

struct ScreenTests {
    @Test func roundsIdleSecondsDownAndClampsToTheWireRange() {
        #expect(ScreenCapturePolicy.wholeIdleSeconds(-0.2) == 0)
        #expect(ScreenCapturePolicy.wholeIdleSeconds(0.9) == 0)
        #expect(ScreenCapturePolicy.wholeIdleSeconds(42.9) == 42)
        #expect(ScreenCapturePolicy.wholeIdleSeconds(999_999_998.9) == 999_999_998)
        #expect(ScreenCapturePolicy.wholeIdleSeconds(1_000_000_000) == 999_999_999)
        #expect(ScreenCapturePolicy.wholeIdleSeconds(.infinity) == 999_999_999)
        #expect(ScreenCapturePolicy.wholeIdleSeconds(.nan) == 999_999_999)
    }

    @Test func sendsIdleSecondsOnEveryWorkRequest() async throws {
        let server = StubServer { _ in .json(200, #"{"request":null}"#) }
        _ = try await server.client.screenWork(host: "host", idleSeconds: 42.9)
        _ = try await server.client.screenWork(host: "host", idleSeconds: 0.1)
        #expect(server.requests.map(\.path) == ["/app/v1/screen/work", "/app/v1/screen/work"])
        #expect(server.requests.map { $0.query("idle") } == ["42", "0"])
        #expect(server.requests.map { $0.query("host") } == ["host", "host"])
        #expect(server.requests.map { $0.query("wait") } == ["25", "25"])
    }

    @Test func decodesIdleAndLookRequests() throws {
        let decoder = SHAFTJSON.decoder()
        let idle = try decoder.decode(ScreenWork.self, from: Data(#"{"request":null}"#.utf8))
        #expect(idle.request == nil)

        for scope in [ScreenScope.window, .screen] {
            let json = #"""
            {"request":{"id":"0123456789abcdef0123456789abcdef","op":"look",
                        "args":{"scope":"\#(scope.rawValue)","never":["example.bank"]}}}
            """#
            let work = try decoder.decode(ScreenWork.self, from: Data(json.utf8))
            let request = try #require(work.request)
            #expect(request.id == "0123456789abcdef0123456789abcdef")
            #expect(request.op == .look)
            #expect(request.args.scope == scope)
            #expect(request.args.never == ["example.bank"])
        }
    }

    @Test func saysWhichWindowIsSharedAndHearsWhetherTheServerTakesIt() async throws {
        let server = StubServer { request in
            .json(200, request.json?["sharing"] == nil ? #"{"ok":true}"# : #"{"ok":true,"sharing":true}"#)
        }
        #expect(try await server.client.linkScreen(host: "h", device: "Mac", version: "1", permission: true) == false)
        #expect(try await server.client.linkScreen(host: "h", device: "Mac", version: "1", permission: true,
                                                   sharing: .init(instance: "example", app: "Sheets")))
        #expect(server.requests.last?.json?["sharing"] as? [String: String] == ["instance": "example", "app": "Sheets"])
    }

    @Test func decodesAPointAndEncodesItsAnswers() throws {
        let json = #"""
        {"request":{"id":"r","op":"point","args":{"scope":"window","never":[],"instance":"example","shared":true,
                                                  "text":"1,250","row":"March","column":"Rent","note":"this one"}}}
        """#
        let args = try #require(SHAFTJSON.decoder().decode(ScreenWork.self, from: Data(json.utf8)).request?.args)
        #expect((args.instance, args.shared, args.text) == ("example", true, "1,250"))
        #expect((args.row, args.column, args.note) == ("March", "Rent", "this one"))

        func result(_ answer: ScreenAnswer) throws -> NSDictionary {
            let body = try #require(JSONSerialization.jsonObject(with: answer.body()) as? [String: Any])
            return NSDictionary(dictionary: try #require(body["result"] as? [String: Any]))
        }
        #expect(try result(.init(host: "h", id: "r", pointer: .init(pointed: false, bundle: "b", matches: ["a | 1"])))
            == ["pointed": false, "bundle": "b", "matches": ["a | 1"]] as NSDictionary)
        let seen = ScreenAnswer.Capture(jpeg: Data([1]), scope: .shared, app: "A", bundle: "b", title: "t", width: 1,
                                        height: 1, lines: ["a | 1"])
        let shared = try result(.init(host: "h", id: "r", result: seen))
        #expect(shared["scope"] as? String == "shared")
        #expect(shared["lines"] as? [String] == ["a | 1"])
    }

    @Test func encodesSuccessAndFailureWithTheirOwnFields() throws {
        let capture = ScreenAnswer.Capture(jpeg: Data([1, 2, 3]), scope: .window, app: "Example",
                                           bundle: "example.app", title: "", width: 800, height: 600)
        let success = ScreenAnswer(host: "host", id: "request", result: capture)
        let json = try #require(JSONSerialization.jsonObject(with: success.body()) as? [String: Any])
        #expect(Set(json.keys) == ["host", "id", "ok", "result"])
        #expect(json["host"] as? String == "host")
        #expect(json["id"] as? String == "request")
        #expect(json["ok"] as? Bool == true)
        let result = try #require(json["result"] as? [String: Any])
        #expect(NSDictionary(dictionary: result) == [
            "jpeg": "AQID", "scope": "window", "app": "Example", "bundle": "example.app", "title": "",
            "width": 800, "height": 600,
        ] as NSDictionary)

        let failure = ScreenAnswer(host: "host", id: "request", error: .noPermission, message: "Permission is off.")
        let error = try #require(JSONSerialization.jsonObject(with: failure.body()) as? [String: Any])
        #expect(NSDictionary(dictionary: error) == [
            "host": "host", "id": "request", "ok": false, "error": "no-permission", "message": "Permission is off.",
        ] as NSDictionary)
    }

    @Test func decodesOptionalScreenAccessAndEncodesGrants() throws {
        let decoder = SHAFTJSON.decoder()
        let served = try DecodingTests.fixture("access")
        #expect(try decoder.decode(AccessResponse.self, from: served).screen != nil)   // the server's own answer
        var access = try #require(JSONSerialization.jsonObject(with: served) as? [String: Any])
        access["screen"] = nil   // a server older than screen_look
        #expect(try decoder.decode(AccessResponse.self, from: JSONSerialization.data(withJSONObject: access)).screen == nil)
        access["screen"] = ["on": true, "alone": false, "never": ["example.bank"],
                            "linked": [["device": "Mac", "version": "1", "permission": false, "seen": 123.5]]]
        let current = try decoder.decode(AccessResponse.self, from: JSONSerialization.data(withJSONObject: access))
        #expect(current.screen == .init(on: true, alone: false, never: ["example.bank"], linked: [
            .init(device: "Mac", version: "1", permission: false, seen: 123.5),
        ]))
        let grants: [(AccessGrant, [String: String])] = [
            (.screen(on: true), ["grant": "screen", "action": "grant"]),
            (.screen(on: false), ["grant": "screen", "action": "revoke"]),
            (.screenAlone(on: true), ["grant": "screen_alone", "action": "grant"]),
            (.screenAlone(on: false), ["grant": "screen_alone", "action": "revoke"]),
            (.screenNever("example.bank"), ["grant": "screen_never", "action": "grant", "what": "example.bank"]),
            (.screenNever("example.bank", action: "revoke"),
             ["grant": "screen_never", "action": "revoke", "what": "example.bank"]),
        ]
        for (grant, expected) in grants {
            let data = try SHAFTJSON.encoder().encode(grant)
            #expect(try JSONSerialization.jsonObject(with: data) as? [String: String] == expected)
        }
    }

    @Test func selectsTheFirstEligibleWindowAndItsDisplay() {
        let main = CGRect(x: 0, y: 0, width: 280, height: 200)
        let other = CGRect(x: -280, y: 0, width: 280, height: 200)
        let target = CGRect(x: -95, y: 0, width: 100, height: 60)
        let windows: [(pid: Int32?, layer: Int, frame: CGRect)] = [
            (nil, 0, main),
            (9, 0, main),
            (7, 1, main),
            (7, 0, CGRect(x: 0, y: 0, width: 99, height: 60)),
            (7, 0, CGRect(x: 0, y: 0, width: 100, height: 59)),
            (7, 0, target),
            (7, 0, main),
        ]
        let front = ScreenCapturePolicy.frontWindow(in: windows, appPID: 7) { $0 }
        #expect(front?.frame == target)
        #expect(ScreenCapturePolicy.frontWindow(in: windows, appPID: nil) { $0 } == nil)
        #expect(ScreenCapturePolicy.display(for: front?.frame, in: [main, other], main: main) { $0 } == other)
        #expect(ScreenCapturePolicy.display(for: nil, in: [main, other], main: main) { $0 } == main)
    }

    @Test func filtersSHAFTAndAllExcludedBundleIDs() {
        let apps: [(pid: Int32, bundle: String?)] = [
            (1, nil), (2, "example.bank"), (3, "example.other"), (4, "example.bank"), (5, "example.shaft"), (6, nil),
        ]
        let never: Set<String> = ["example.bank"]
        #expect(ScreenCapturePolicy.isNever("example.bank", in: never))
        #expect(!ScreenCapturePolicy.isNever(nil, in: never))
        let excluded = ScreenCapturePolicy.excludedApplications(
            in: apps, shaftPID: 1, shaftBundle: "example.shaft", never: never
        ) { $0 }
        #expect(excluded.map { $0.pid } == [1, 2, 4, 5])
    }

    @Test func fitsJPEGDimensionsAndRetriesAtTheSizeLimit() {
        #expect(ScreenCapturePolicy.jpegSize(width: 4096, height: 3000) == (2048, 1500))
        #expect(ScreenCapturePolicy.jpegSize(width: 1500, height: 3000) == (1024, 2048))
        #expect(ScreenCapturePolicy.jpegSize(width: 1, height: 9000) == (1, 2048))
        #expect(ScreenCapturePolicy.jpegSize(width: 1920, height: 1080) == (1920, 1080))
        #expect(ScreenCapturePolicy.jpegRetryQuality(bytes: 4_000_000) == nil)
        #expect(ScreenCapturePolicy.jpegRetryQuality(bytes: 4_000_001) == 0.5)
    }
}
