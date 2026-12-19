import SHAFTKit
import SwiftUI
import WidgetKit

/// Everything that waits for the operator: the Home Screen (small, medium) and the Lock Screen.
struct WaitingWidget: Widget {
    var body: some WidgetConfiguration {
        StaticConfiguration(kind: "Waiting", provider: WaitingProvider()) { entry in
            WaitingWidgetView(entry: entry)
                .containerBackground(Color.canvas, for: .widget)
        }
        .configurationDisplayName("Waiting for You")
        .description("Approvals, questions and due reminders. Complete a reminder without opening SHAFT.")
        .supportedFamilies([.systemSmall, .systemMedium, .accessoryRectangular, .accessoryCircular, .accessoryInline])
        .pushHandler(SHAFTWidgetPush.self)
    }
}

struct WaitingWidgetView: View {
    let entry: SHAFTEntry

    var body: some View { Text("") }
}
