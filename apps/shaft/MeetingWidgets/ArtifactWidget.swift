import AppIntents
import SHAFTKit
import SwiftUI
import WidgetKit

struct ArtifactEntry: TimelineEntry {
    let date: Date
    let content: WidgetPageContent
    var ref: WidgetPageRef?
    var name: String?
}

struct ArtifactWidget: Widget {
    var body: some WidgetConfiguration {
        AppIntentConfiguration(kind: "Artifact", intent: ChooseArtifactIntent.self, provider: ArtifactProvider()) { entry in
            ArtifactWidgetView(entry: entry)
                .containerBackground(Color.canvas, for: .widget)
                .widgetURL(entry.content.link(for: entry.ref))
        }
        .configurationDisplayName(LocalizedStringResource("Artifact", table: "ArtifactWidget"))
        .description(LocalizedStringResource("A summary of one artifact or document.", table: "ArtifactWidget"))
        .supportedFamilies([.systemSmall, .systemMedium, .systemLarge])
        .pushHandler(SHAFTWidgetPush.self)
    }
}

struct ChooseArtifactIntent: WidgetConfigurationIntent {
    static let title: LocalizedStringResource = LocalizedStringResource("Artifact", table: "ArtifactWidget")
    static let description = IntentDescription(
        LocalizedStringResource("The artifact or document this widget shows.", table: "ArtifactWidget")
    )

    @Parameter(title: LocalizedStringResource("Artifact or document", table: "ArtifactWidget"))
    var artifact: ArtifactEntity?
}

struct ArtifactProvider: AppIntentTimelineProvider {
    func placeholder(in context: Context) -> ArtifactEntry {
        ArtifactEntry(date: .now, content: .notChosen)
    }

    func snapshot(for configuration: ChooseArtifactIntent, in context: Context) async -> ArtifactEntry {
        guard let choice = configuration.artifact, let ref = WidgetPageRef(id: choice.id) else {
            return placeholder(in: context)
        }
        return await load(ref)
    }

    func timeline(for configuration: ChooseArtifactIntent, in context: Context) async -> Timeline<ArtifactEntry> {
        let entry: ArtifactEntry
        if let choice = configuration.artifact, let ref = WidgetPageRef(id: choice.id) {
            entry = await load(ref, registerPush: true)
        } else {
            entry = placeholder(in: context)
        }
        let minutes: Double = switch entry.content {
        case .page(_, _, failure: .some(_)), .unavailable: 15
        default: 30
        }
        return Timeline(entries: [entry], policy: .after(entry.date.addingTimeInterval(minutes * 60)))
    }

    private func load(_ ref: WidgetPageRef, registerPush: Bool = false) async -> ArtifactEntry {
        guard let loader = try? WidgetLoader.forExtension() else {
            return ArtifactEntry(date: .now, content: .unavailable(.notReachable), ref: ref, name: ref.pin.title)
        }
        async let content = loader.loadPage(ref)
        if registerPush { await WidgetData.registerPush(with: loader) }
        let loaded = await content
        let title: String? = switch loaded {
        case .page(let page, _, _): page.title
        case .gone, .notPaired: nil
        default: ref.pin.title
        }
        return ArtifactEntry(date: .now, content: loaded, ref: ref, name: title)
    }
}
