import SHAFTKit
import SwiftUI
import WidgetKit

/// One instance: what it does, its last line, and Write, Dictate and Talk.
struct InstanceWidget: Widget {
    var body: some WidgetConfiguration {
        AppIntentConfiguration(kind: "Instance", intent: ChooseInstanceIntent.self, provider: InstanceProvider()) { entry in
            InstanceWidgetView(entry: entry)
                .containerBackground(Color.canvas, for: .widget)
        }
        .configurationDisplayName("Instance")
        .description("What an instance is doing, its last message, and a way to write, dictate or talk to it.")
        .supportedFamilies([.systemMedium])
        .pushHandler(SHAFTWidgetPush.self)
    }
}

struct InstanceWidgetView: View {
    let entry: SHAFTEntry

    var body: some View { Text("") }
}

/// Talk, one tap from the Lock Screen.
struct TalkWidget: Widget {
    var body: some WidgetConfiguration {
        AppIntentConfiguration(kind: "Talk", intent: ChooseInstanceIntent.self, provider: TalkProvider()) { entry in
            Button(intent: StartChatIntent(.talk, instance: entry.instance.map(InstanceEntity.init(id:)))) {
                Image(systemName: "waveform")
                    .font(.title2)
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                    .background { AccessoryWidgetBackground().clipShape(Circle()) }
            }
            .buttonStyle(.plain)
            .accessibilityLabel("Talk")
            .containerBackground(.clear, for: .widget)
        }
        .configurationDisplayName("Talk")
        .description("Open SHAFT ready to talk with an instance.")
        .supportedFamilies([.accessoryCircular])
    }
}

/// Nothing to read and nothing to refresh: only the instance chosen.
struct TalkProvider: AppIntentTimelineProvider {
    func placeholder(in context: Context) -> SHAFTEntry { SHAFTEntry(date: .now, content: .unavailable) }

    func snapshot(for configuration: ChooseInstanceIntent, in context: Context) async -> SHAFTEntry {
        SHAFTEntry(date: .now, content: .unavailable, instance: configuration.instance?.id)
    }

    func timeline(for configuration: ChooseInstanceIntent, in context: Context) async -> Timeline<SHAFTEntry> {
        Timeline(entries: [await snapshot(for: configuration, in: context)], policy: .never)
    }
}
