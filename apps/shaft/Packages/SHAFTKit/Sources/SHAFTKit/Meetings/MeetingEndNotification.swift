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

    public static func content(for question: MeetingEndQuestion) -> UNMutableNotificationContent {
        let content = UNMutableNotificationContent()
        content.title = question.headline
        content.body = question.detail
        content.sound = .default
        content.categoryIdentifier = category(for: question)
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
