import Foundation
import UserNotifications

/// The local notifications a recording posts in the background when it asks whether to stop, and when the longest
/// recording limit stops it. Shared by iOS (via SHAFTKit) and watchOS (compiled directly).
public enum MeetingEndNotification {
    public enum Action: Sendable, Equatable {
        case keep
        case stop
    }

    public static let endCategory = "shaft.meeting.end"
    public static let longestCategory = "shaft.meeting.longest"
    public static let keepAction = "meeting.keep"
    public static let stopAction = "meeting.stop"
    public static let requestIdentifier = "meeting-end-question"

    public static var notificationCategories: [UNNotificationCategory] {
        [
            UNNotificationCategory(
                identifier: endCategory,
                actions: [
                    UNNotificationAction(identifier: keepAction, title: MeetingEndQuestion.silence.keepTitle, options: []),
                    UNNotificationAction(identifier: stopAction, title: "Stop Recording", options: []),
                ],
                intentIdentifiers: [],
                options: []
            ),
            UNNotificationCategory(
                identifier: longestCategory,
                actions: [
                    UNNotificationAction(identifier: keepAction,
                                         title: MeetingEndQuestion.longest(stopsAt: .distantFuture).keepTitle,
                                         options: []),
                    UNNotificationAction(identifier: stopAction, title: "Stop Recording", options: []),
                ],
                intentIdentifiers: [],
                options: []
            ),
        ]
    }

    public static func category(for question: MeetingEndQuestion) -> String {
        if case .longest = question { longestCategory } else { endCategory }
    }

    public static func isCategory(_ identifier: String) -> Bool {
        identifier == endCategory || identifier == longestCategory
    }

    public static func action(_ identifier: String) -> Action? {
        switch identifier {
        case keepAction: .keep
        case stopAction: .stop
        default: nil
        }
    }

    private static let recordingKey = "meeting_recording"

    /// A press of Keep or Stop, with the recording and the kind of question it was asked about: a notification answered
    /// late must not stop or extend the next recording, nor answer another question.
    public struct Answer: Sendable, Equatable {
        public let action: Action
        let recording: TimeInterval
        let category: String

        public init?(actionIdentifier: String, content: UNNotificationContent) {
            guard let action = MeetingEndNotification.action(actionIdentifier),
                  let recording = content.userInfo[recordingKey] as? TimeInterval else { return nil }
            self.action = action
            self.recording = recording
            category = content.categoryIdentifier
        }

        public func fits(recording started: Date?, question: MeetingEndQuestion?) -> Bool {
            guard started?.timeIntervalSince1970 == recording else { return false }
            return action == .stop || question.map(MeetingEndNotification.category(for:)) == category
        }
    }

    public static func content(for question: MeetingEndQuestion, recording: Date) -> UNMutableNotificationContent {
        let content = UNMutableNotificationContent()
        content.title = question.headline
        content.body = question.detail
        content.sound = .default
        content.categoryIdentifier = category(for: question)
        content.userInfo = [recordingKey: recording.timeIntervalSince1970]
        return content
    }

    public static func stoppedContent() -> UNMutableNotificationContent {
        let content = UNMutableNotificationContent()
        content.title = "Recording stopped and saved"
        content.body = "It reached the longest recording you allow."
        content.sound = .default
        return content
    }
}
