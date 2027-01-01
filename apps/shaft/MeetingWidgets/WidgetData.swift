import AppIntents
import SHAFTKit
import SwiftUI
import WidgetKit

/// One moment of a SHAFT widget.
struct SHAFTEntry: TimelineEntry {
    let date: Date
    let content: WidgetContent
    /// The instance the widget is set to; nil for the first one.
    var instance: String?
    /// What a tap opens, for a widget that only leads into the app.
    var link: URL?
}

/// Reads the server for a timeline, and tells it where to send the widgets' refresh.
enum WidgetData {
    static func load() async -> WidgetContent {
        guard let loader = try? WidgetLoader.forExtension() else { return .unavailable }
        async let content = loader.load()
        await registerPush(with: loader)
        return await content
    }

    static func registerPush(with loader: WidgetLoader) async {
        if let token = await WidgetCenter.shared.currentPushInfo?.token, let topic {
            await loader.register(token: token, environment: .current(), topic: topic)
        }
    }

    /// What the widget gallery shows: the operator's own data, nothing made up; the last kept, at once, or before the
    /// first widget the server's.
    static func preview() async -> WidgetContent {
        guard let loader = try? WidgetLoader.forExtension() else { return .unavailable }
        guard let snapshot = loader.keptSnapshot() else { return await loader.load() }
        return .snapshot(snapshot, unreachable: false)
    }

    /// The system draws a placeholder redacted: only its shape shows.
    static func placeholder() -> WidgetContent {
        guard let snapshot = (try? WidgetLoader.forExtension())?.keptSnapshot() else { return .unavailable }
        return .snapshot(snapshot, unreachable: false)
    }

    /// When to ask again without a push: sooner while the Mac does not answer, and as the next reminder falls due.
    static func next(after content: WidgetContent, now: Date = .now) -> Date {
        switch content {
        case .snapshot(let snapshot, unreachable: false):
            let usual = now.addingTimeInterval(30 * 60)
            guard let due = snapshot.nextReminder, due > now else { return usual }
            return min(usual, due.addingTimeInterval(5))
        case .snapshot, .unavailable: return now.addingTimeInterval(15 * 60)
        case .notPaired: return now.addingTimeInterval(60 * 60)
        }
    }

    /// The app's bundle id, which the server's push topic starts with: this extension's without its last part.
    private static var topic: String? {
        guard let id = Bundle.main.bundleIdentifier, let dot = id.lastIndex(of: ".") else { return nil }
        return String(id[..<dot])
    }
}

/// The system refreshes the widgets when a WidgetKit push comes, and calls this when their token changes. The refresh
/// it starts sends the new token to the server (`WidgetData.load`), with time to finish that this call does not have.
struct SHAFTWidgetPush: WidgetPushHandler {
    init() {}

    func pushTokenDidChange(_ pushInfo: WidgetPushInfo, widgets: [WidgetInfo]) {
        WidgetCenter.shared.reloadAllTimelines()
    }
}

struct WaitingProvider: TimelineProvider {
    func placeholder(in context: Context) -> SHAFTEntry { SHAFTEntry(date: .now, content: WidgetData.placeholder()) }

    func getSnapshot(in context: Context, completion: @escaping @Sendable (SHAFTEntry) -> Void) {
        Task { completion(SHAFTEntry(date: .now, content: await WidgetData.preview())) }
    }

    func getTimeline(in context: Context, completion: @escaping @Sendable (Timeline<SHAFTEntry>) -> Void) {
        Task {
            let content = await WidgetData.load()
            completion(Timeline(entries: [SHAFTEntry(date: .now, content: content)],
                                policy: .after(WidgetData.next(after: content))))
        }
    }
}

struct ChooseInstanceIntent: WidgetConfigurationIntent {
    static let title: LocalizedStringResource = "Instance"
    static let description = IntentDescription("The instance this widget shows.")

    @Parameter(title: "Instance") var instance: InstanceEntity?
}

struct InstanceProvider: AppIntentTimelineProvider {
    func placeholder(in context: Context) -> SHAFTEntry { SHAFTEntry(date: .now, content: WidgetData.placeholder()) }

    func snapshot(for configuration: ChooseInstanceIntent, in context: Context) async -> SHAFTEntry {
        SHAFTEntry(date: .now, content: await WidgetData.preview(), instance: configuration.instance?.id)
    }

    func timeline(for configuration: ChooseInstanceIntent, in context: Context) async -> Timeline<SHAFTEntry> {
        let content = await WidgetData.load()
        return Timeline(entries: [SHAFTEntry(date: .now, content: content, instance: configuration.instance?.id)],
                        policy: .after(WidgetData.next(after: content)))
    }
}

/// The circle beside a due reminder: done, without opening the app. The system reloads the widget after it, so a
/// reminder moved or finished elsewhere shows as it is now.
struct CompleteReminderIntent: AppIntent {
    static let title: LocalizedStringResource = "Complete Reminder"
    static let isDiscoverable = false
    static let supportedModes: IntentModes = .background

    @Parameter(title: "Reminder") var reminder: String
    @Parameter(title: "Due") var firedAt: Date?
    @Parameter(title: "Revision") var rev: Int?

    init() {}

    init(_ item: WaitingItem) {
        reminder = item.itemID
        firedAt = item.at
        rev = item.rev
    }

    func perform() async throws -> some IntentResult {
        try await WidgetLoader.forExtension().completeReminder(reminder, firedAt: firedAt, rev: rev)
        return .result()
    }
}
