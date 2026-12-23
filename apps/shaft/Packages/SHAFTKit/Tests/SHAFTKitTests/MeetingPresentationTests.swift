import Foundation
import Testing
@testable import SHAFTKit

struct MeetingPresentationTests {
    private static func meeting(_ id: String, _ started: String, state: String = "ready",
                                account: String? = nil, unnamedSpeakers: Int? = nil,
                                expectedSize: Int? = nil, chunks: [Int] = [], namesLeft: Bool? = nil,
                                readyAt: String? = nil) throws -> Meeting {
        let countField = unnamedSpeakers.map { ", \"unnamed_speakers\": \($0)" } ?? ""
        let sizeField = expectedSize.map { ", \"expected_size\": \($0)" } ?? ""
        let leftField = namesLeft.map { ", \"names_left\": \($0)" } ?? ""
        let readyField = readyAt.map { ", \"ready_at\": \"\($0)\"" } ?? ""
        let json = """
        {"id": "\(id)", "title": "\(id)", "created": "\(started)", "started": "\(started)", "ended": null,
         "mode": "online", "device": "example", "account": \(account.map { "\"\($0)\"" } ?? "null"),
         "state": "\(state)", "error": null, "size": 10,
         "sha256": null, "ext": "m4a", "channels": null, "chunk_size": 4, "chunks_received": \(chunks),
         "processed_with": null\(countField)\(sizeField)\(leftField)\(readyField)}
        """
        return try SHAFTJSON.decoder().decode(Meeting.self, from: Data(json.utf8))
    }

    @Test func uploadFractionCountsBytesFromDistinctValidChunks() throws {
        let started = "2026-12-01T10:00:00Z"
        let partial = try Self.meeting("partial", started, state: "uploading",
                                       expectedSize: 10, chunks: [2, 0, 0, -1, 3, Int.max])
        #expect(partial.uploadFraction == 0.6)
        let complete = try Self.meeting("complete", started, state: "uploading", expectedSize: 10, chunks: [0, 1, 2])
        #expect(complete.uploadFraction == 1)
        #expect(MeetingPresentation.uploadPercentText(1) == "100%")
    }

    @Test func uploadFractionRequiresAnUploadingMeetingWithAKnownPositiveSize() throws {
        let started = "2026-12-01T10:00:00Z"
        #expect(try Self.meeting("old", started, state: "uploading", chunks: [0]).uploadFraction == nil)
        #expect(try Self.meeting("empty", started, state: "uploading", expectedSize: 0).uploadFraction == nil)
        #expect(try Self.meeting("queued", started, state: "queued", expectedSize: 10).uploadFraction == nil)
        #expect(try Self.meeting("new", started, state: "uploading", expectedSize: 10).uploadFraction == 0)
    }

    @Test func statusUsesTheStateBeforeFilingAndFilingBeforeUnnamedVoices() throws {
        let states: [(String, MeetingStatus)] = [
            ("failed", .failed), ("uploading", .sending), ("queued", .waiting), ("processing", .transcribing),
        ]
        for (state, expected) in states {
            let meeting = try Self.meeting(state, "2026-12-01T10:00:00Z", state: state, unnamedSpeakers: 3)
            #expect(MeetingStatus(meeting) == expected)
        }
        let unfiled = try Self.meeting("unfiled", "2026-12-01T10:00:00Z", unnamedSpeakers: 3)
        #expect(MeetingStatus(unfiled) == .needsAccount)
        let unnamed = try Self.meeting("unnamed", "2026-12-01T10:00:00Z", account: "example", unnamedSpeakers: 3)
        #expect(MeetingStatus(unnamed) == .unnamedVoices)
        let ready = try Self.meeting("ready", "2026-12-01T10:00:00Z", account: "example", unnamedSpeakers: 0)
        #expect(MeetingStatus(ready) == .ready)
    }

    @Test func unknownStateAndMissingSpeakerCountDoNotClaimAFiledMeetingIsReady() throws {
        let oldServer = try Self.meeting("old", "2026-12-01T10:00:00Z", account: "example")
        #expect(oldServer.unnamedSpeakers == nil)
        #expect(MeetingStatus(oldServer) == nil)
        let unknown = try Self.meeting("unknown", "2026-12-01T10:00:00Z", state: "unknown", unnamedSpeakers: 0)
        #expect(MeetingStatus(unknown) == nil)
        let unfiled = try Self.meeting("unfiled", "2026-12-01T10:00:00Z")
        #expect(MeetingStatus(unfiled) == .needsAccount)
    }

    @Test func leftVoicesDecodeAndHaveReadyStatusWithoutAWaitingLabel() throws {
        let stamp = "2026-12-01T10:00:00Z"
        let left = try Self.meeting("example", stamp, account: "example", unnamedSpeakers: 3,
                                    namesLeft: true, readyAt: stamp)
        #expect(left.namesLeft == true)
        #expect(left.readyAt == SHAFTJSON.parseStamp(stamp))
        #expect(MeetingStatus(left) == .ready)
        #expect(MeetingStatus(left)?.label == "Ready")
        #expect(MeetingStatus(left)?.explanation == "The meeting is filed and no voice is waiting for a name.")
        #expect(MeetingPresentation.voicesToName(left) == nil)
        #expect(MeetingPresentation.speakerSummary(unnamed: 3, namesLeft: true) == "3 left unnamed")
        let old = try Self.meeting("example", stamp, account: "example", unnamedSpeakers: 3)
        #expect(old.namesLeft == nil && old.readyAt == nil)
        #expect(MeetingPresentation.voicesToName(old) == "3 voices to name")
        #expect(MeetingPresentation.speakerSummary(unnamed: 3, namesLeft: false) == "3 unnamed")
    }

    @Test func voicesToNameUsesSingularAndPlural() {
        #expect(MeetingPresentation.voicesToName(1) == "1 voice to name")
        #expect(MeetingPresentation.voicesToName(3) == "3 voices to name")
    }

    @Test func sectionsPutProgressAndFilingBeforeDaysAndIncludeEachMeetingOnce() throws {
        let now = try #require(SHAFTJSON.parseStamp("2026-12-01T13:00:00+01:00"))
        let meetings = try [
            Self.meeting("filed", "2026-12-01T12:00:00+01:00", account: "example"),
            Self.meeting("queued", "2026-12-01T11:00:00+01:00", state: "queued"),
            Self.meeting("unfiled", "2026-12-01T10:00:00+01:00"),
            Self.meeting("uploading", "2026-12-01T09:00:00+01:00", state: "uploading"),
            Self.meeting("olderUnfiled", "2026-11-30T12:00:00+01:00"),
            Self.meeting("processing", "2026-11-30T11:00:00+01:00", state: "processing", account: "example"),
            Self.meeting("failed", "2026-11-30T10:00:00+01:00", state: "failed"),
        ]
        let sections = MeetingPresentation.sections(meetings, now: now, calendar: Self.calendar)
        #expect(sections.map(\.title) == ["In Progress", "To File", "Today", "Yesterday"])
        #expect(sections.map { $0.meetings.map(\.id) }
                == [["queued", "uploading", "processing"], ["unfiled", "olderUnfiled"], ["filed"], ["failed"]])
    }

    @Test func sectionsOmitEmptySections() throws {
        let now = try #require(SHAFTJSON.parseStamp("2026-12-01T13:00:00+01:00"))
        let filed = try Self.meeting("filed", "2026-12-01T12:00:00+01:00", account: "example")
        #expect(MeetingPresentation.sections([filed], now: now, calendar: Self.calendar).map(\.title) == ["Today"])
        #expect(MeetingPresentation.sections([], now: now, calendar: Self.calendar).isEmpty)
    }

    private static var calendar: Calendar {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(identifier: "Europe/Rome")!
        calendar.locale = Locale(identifier: "en_GB")
        return calendar
    }

    @Test func daySectionsKeepOrderAndNameTodayYesterdayWeekAndMonth() throws {
        let now = try #require(SHAFTJSON.parseStamp("2026-12-01T13:00:00+01:00"))
        let meetings = try [
            Self.meeting("a", "2026-12-01T09:00:00+01:00"),
            Self.meeting("b", "2026-12-01T00:10:00+01:00"),
            Self.meeting("c", "2026-11-30T23:50:00+01:00"),
            Self.meeting("d", "2026-11-27T10:00:00+01:00"),
            Self.meeting("e", "2026-11-20T10:00:00+01:00"),
            Self.meeting("f", "2026-10-02T10:00:00+02:00"),
        ]
        let sections = MeetingPresentation.daySections(meetings, now: now, calendar: Self.calendar)
        #expect(sections.map(\.title) == ["Today", "Yesterday", "This Week", "November 2026", "October 2026"])
        #expect(sections.map { $0.meetings.map(\.id) } == [["a", "b"], ["c"], ["d"], ["e"], ["f"]])
    }

    @Test func olderThanSweepsOnlyFinishedMeetingsPastTheCutoff() throws {
        let now = try #require(SHAFTJSON.parseStamp("2026-12-03T12:00:00+01:00"))
        let meetings = try [
            Self.meeting("fiveDaysOld", "2026-11-28T12:00:00+01:00"),
            Self.meeting("eightDaysOld", "2026-11-25T12:00:00+01:00"),
            Self.meeting("recent", "2026-11-20T10:00:00+01:00"),
            Self.meeting("old", "2026-08-01T10:00:00+02:00"),
            Self.meeting("oldFailed", "2026-07-01T10:00:00+02:00", state: "failed"),
            Self.meeting("oldQueued", "2026-07-01T10:00:00+02:00", state: "queued"),
            Self.meeting("ancient", "2025-10-01T10:00:00+02:00"),
        ]
        func ids(_ age: MeetingPresentation.DeleteAge) -> [String] {
            MeetingPresentation.olderThan(age, meetings, now: now, calendar: Self.calendar).map(\.id)
        }
        let ages = MeetingPresentation.deleteAges
        #expect(ages.map(\.label) == [
            "Older Than a Week", "Older Than a Month", "Older Than 3 Months",
            "Older Than 6 Months", "Older Than a Year",
        ])
        #expect(ages.map(ids) == [
            ["eightDaysOld", "recent", "old", "oldFailed", "ancient"],
            ["old", "oldFailed", "ancient"],
            ["old", "oldFailed", "ancient"],
            ["ancient"],
            ["ancient"],
        ])
    }

    private static func segment(_ speaker: String, _ start: Double, _ end: Double, _ text: String) -> MeetingTranscript.Segment {
        .init(start: start, end: end, channel: 0, speaker: speaker, text: text)
    }

    @Test func transcriptJoinsOneSpeakersSegmentsIntoTurnsAndBreaksAtGapsAndPauses() {
        let segments = [
            Self.segment("M1", 0, 4, "Shall we start"),
            Self.segment("M1", 4.5, 7, " with the budget? "),
            Self.segment("S1", 8, 12, "Yes."),
            Self.segment("S1", 50, 52, "Still there?"),       // a pause of 38 s: a new turn
            Self.segment("S1", 70, 72, "Back."),              // after the gap: a new turn
            Self.segment("S2", 80, 81, "   "),                // empty text: dropped
        ]
        let gap = MeetingTranscript.Gap(start: 60, end: 60, reason: "phone call", wallSeconds: 40)
        let items = MeetingPresentation.transcriptItems(segments, gaps: [gap])
        #expect(items == [
            .turn(speaker: "M1", start: 0, text: "Shall we start with the budget?"),
            .turn(speaker: "S1", start: 8, text: "Yes."),
            .turn(speaker: "S1", start: 50, text: "Still there?"),
            .gap(gap),
            .turn(speaker: "S1", start: 70, text: "Back."),
        ])
    }

    @Test func aGapAfterTheLastSegmentIsKept() {
        let gap = MeetingTranscript.Gap(start: 99, end: 120, reason: "upload cut")
        #expect(MeetingPresentation.transcriptItems([Self.segment("M1", 0, 1, "Hi")], gaps: [gap])
                == [.turn(speaker: "M1", start: 0, text: "Hi"), .gap(gap)])
    }

    @Test func transcriptionFormatsPercentAndTimeLeft() {
        let progress = Meeting.Progress(stage: "transcribing", fraction: 0.429, etaSeconds: 200, updated: nil)
        #expect(MeetingPresentation.transcriptionLabel(progress) == "Transcribing… 42%")
        #expect(MeetingPresentation.transcriptionLabel(nil) == "Transcribing…")
        #expect(MeetingPresentation.transcriptionPercent(0.57) == 57)
        #expect(MeetingPresentation.transcriptionPercent(0.57.nextDown) == 56)
        #expect(MeetingPresentation.transcriptionPercent(1) == 99)
        #expect(MeetingPresentation.transcriptionETA(59) == "less than a minute left")
        #expect(MeetingPresentation.transcriptionETA(60, abbreviated: false) == "about 1 minute left")
        #expect(MeetingPresentation.transcriptionETA(200) == "about 3 min left")
        #expect(MeetingPresentation.transcriptionETA(200, abbreviated: false) == "about 3 minutes left")
        #expect(MeetingPresentation.transcriptionETA(nil) == nil)
        #expect(MeetingPresentation.transcriptionStage("transcribing") == "Writing down the words")
        #expect(MeetingPresentation.transcriptionStage("new_stage") == "Processing the recording")
    }

    @Test func durationsAndClocksReadAtAGlance() {
        #expect(MeetingPresentation.duration(16.4) == "16 s")
        #expect(MeetingPresentation.duration(42 * 60 + 10) == "42 min")
        #expect(MeetingPresentation.duration(3600 + 5 * 60) == "1 h 05 min")
        #expect(MeetingPresentation.clock(8) == "0:08")
        #expect(MeetingPresentation.clock(12 * 60 + 34) == "12:34")
        #expect(MeetingPresentation.clock(3735) == "1:02:15")
    }

    @Test func transcriptFilenameUsesTitleDateAndSanitisesSeparators() throws {
        let started = try #require(SHAFTJSON.parseStamp("2026-12-01T23:30:00Z"))
        let utc = try #require(TimeZone(secondsFromGMT: 0))
        let rome = try #require(TimeZone(identifier: "Europe/Rome"))
        #expect(MeetingPresentation.transcriptFilename(title: "Weekly sync", started: started, timeZone: utc)
                == "Weekly sync 2026-12-01.txt")
        #expect(MeetingPresentation.transcriptFilename(title: "Weekly sync", started: started, timeZone: rome)
                == "Weekly sync 2026-12-02.txt")
        #expect(MeetingPresentation.transcriptFilename(title: "Q1/Q2: Review", started: started, timeZone: utc)
                == "Q1-Q2- Review 2026-12-01.txt")
        #expect(MeetingPresentation.transcriptFilename(title: "", started: started, timeZone: utc)
                == "Untitled meeting 2026-12-01.txt")
        #expect(MeetingPresentation.transcriptFilename(title: "   ", started: started, timeZone: utc)
                == "Untitled meeting 2026-12-01.txt")
        // Review finding: a leading dot made a hidden file, a long title a name the volume refuses.
        #expect(MeetingPresentation.transcriptFilename(title: "..Planning\nQ4", started: started, timeZone: utc)
                == "Planning Q4 2026-12-01.txt")
        let long = MeetingPresentation.transcriptFilename(title: String(repeating: "a", count: 250), started: started,
                                                          timeZone: utc)
        #expect(long == String(repeating: "a", count: 200) + " 2026-12-01.txt")
    }
}
