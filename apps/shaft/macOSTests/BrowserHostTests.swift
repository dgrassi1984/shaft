import Foundation
import Testing

struct BrowserHostTests {
    @Test func nativeOriginIsAnExactArgument() {
        let origin = "chrome-extension://jpofceidghbgfjeknkjklabphjpnlnhc/"
        #expect(BrowserHost.isHostLaunch(["SHAFT", origin, "--parent-window=0"]))
        for argument in [String(origin.dropLast()), origin + "popup.html", "--origin=" + origin,
                         "chrome-extension://aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/"] {
            #expect(!BrowserHost.isHostLaunch(["SHAFT", argument]))
        }
        #expect(BrowserHost.run(arguments: ["SHAFT"]) == nil)
    }

    @Test func nativeFramesRoundTripUntilEOF() throws {
        let hello = Data(#"{"hello":1}"#.utf8)
        let answer = Data(#"{"ok":true}"#.utf8)
        let first = try BrowserHost.frame(hello)
        #expect(Array(first.prefix(4)) == [11, 0, 0, 0])
        try withInput(first + BrowserHost.frame(answer)) { (input: FileHandle) throws in
            #expect(try BrowserHost.readFrame(from: input) == hello)
            #expect(try BrowserHost.readFrame(from: input) == answer)
            #expect(try BrowserHost.readFrame(from: input) == nil)
        }
    }

    @Test func frameLimitsAreDirectional() throws {
        let outgoing = Data(count: 1_048_576)
        #expect(try BrowserHost.frame(outgoing).count == 1_048_580)
        #expect(throws: BrowserHost.FrameError.invalidLength) {
            try BrowserHost.frame(Data(count: 1_048_577))
        }
        try withInput(Data([1, 0, 16, 0]) + Data(count: 1_048_577)) { (input: FileHandle) throws in
            #expect(try BrowserHost.readFrame(from: input)?.count == 1_048_577)
        }
        try withInput(Data([1, 0, 0, 4])) { (input: FileHandle) throws in
            #expect(throws: BrowserHost.FrameError.invalidLength) { try BrowserHost.readFrame(from: input) }
        }
        try withInput(Data([0, 0, 0, 4])) { (input: FileHandle) throws in
            #expect(throws: BrowserHost.FrameError.incomplete) { try BrowserHost.readFrame(from: input) }
        }
    }

    @Test(arguments: [[UInt8(2), 0], [2, 0, 0, 0, 1]])
    func partialFramesAreErrors(_ bytes: [UInt8]) throws {
        try withInput(Data(bytes)) { (input: FileHandle) throws in
            #expect(throws: BrowserHost.FrameError.incomplete) { try BrowserHost.readFrame(from: input) }
        }
    }

    private func withInput(_ bytes: Data, check: (FileHandle) throws -> Void) throws {
        let path = FileManager.default.temporaryDirectory.appending(path: UUID().uuidString)
        try bytes.write(to: path)
        defer { try? FileManager.default.removeItem(at: path) }
        let input = try FileHandle(forReadingFrom: path)
        defer { try? input.close() }
        try check(input)
    }
}
