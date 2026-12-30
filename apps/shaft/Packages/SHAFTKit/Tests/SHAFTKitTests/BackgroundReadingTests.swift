import Foundation
import Testing
@testable import SHAFTKit

/// The Mac chat stalled 100 ms and more every few seconds: the checks for who uses the microphone waited for Core
/// Audio on the main thread.
@MainActor
struct BackgroundReadingTests {
    private final class Source: @unchecked Sendable {
        private let lock = NSLock()
        private var stored = "a"
        private var onMain: [Bool] = []
        let gate = DispatchSemaphore(value: 0)
        var value: String {
            get { lock.withLock { stored } }
            set { lock.withLock { stored = newValue } }
        }
        var readsOnMain: [Bool] { lock.withLock { onMain } }
        func read() -> String {
            let main = Thread.isMainThread
            lock.withLock { onMain.append(main) }
            if !main { gate.wait() }
            return value
        }
    }

    @Test func onlyTheFirstReadingWaitsOnTheMainThread() async {
        let source = Source()
        let reading = BackgroundReading { source.read() }
        var changes = 0
        reading.onChange = { changes += 1 }
        #expect(reading.value(at: 0) == "a")
        #expect(source.readsOnMain == [true])

        source.value = "b"
        #expect(reading.value(at: 1) == "a")   // answers at once; the next reading is under way
        #expect(reading.value(at: 60) == "a")  // still late: neither a second reading nor a wait here
        source.gate.signal()
        #expect(await eventually { changes == 1 })
        #expect(source.readsOnMain == [true, false])
        #expect(reading.value(at: 1.1) == "b")
    }

    @Test func theRepeatedMicrophoneChecksReadInTheBackground() throws {
        let mac = URL(filePath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
            .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent().appending(path: "macOS")
        for (file, call) in [("Cowork/CoworkMacSystem.swift", "MeetingCallDetector.otherMicrophoneUser()"),
                             ("Meetings/MeetingPrompter.swift", "MeetingCallDetector.appsHoldingMicrophone()")] {
            let source = try String(contentsOf: mac.appending(path: file), encoding: .utf8)
            #expect(source.components(separatedBy: call).count == 2)
            #expect(source.contains("BackgroundReading { \(call) }"))
        }
    }

    @Test func aReadingFromBeforeAPauseIsNotTrusted() {
        let source = Source()
        let reading = BackgroundReading { source.read() }
        #expect(reading.value(at: 0) == "a")
        source.value = "b"
        #expect(reading.value(at: 30) == "b")
        #expect(source.readsOnMain == [true, true])
    }
}
