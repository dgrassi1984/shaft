import AppIntents
import SHAFTKit
import SwiftUI
import WidgetKit

struct ChatControlIntent: ControlConfigurationIntent {
    static let title: LocalizedStringResource = "Instance"

    @Parameter(title: "Instance") var instance: InstanceEntity?
}

/// Talk, Dictate and Write in Control Center, on the Lock Screen and on the Action button, each for a chosen instance
/// (the chat last open when none is).
@MainActor
private func chatControl(_ kind: String, _ start: ChatStartOption, _ title: LocalizedStringResource, symbol: String)
    -> some ControlWidgetConfiguration {
    AppIntentControlConfiguration(kind: kind, intent: ChatControlIntent.self) { configuration in
        ControlWidgetButton(action: StartChatIntent(start, instance: configuration.instance)) {
            Label {
                Text(title)
                if let instance = configuration.instance { Text(instance.id) }
            } icon: {
                Image(systemName: symbol)
            }
        }
    }
    .displayName(title)
}

struct TalkControl: ControlWidget {
    var body: some ControlWidgetConfiguration { chatControl("TalkToInstance", .talk, "Talk", symbol: "waveform") }
}

struct DictateControl: ControlWidget {
    var body: some ControlWidgetConfiguration { chatControl("DictateToInstance", .dictate, "Dictate", symbol: "mic") }
}

struct WriteControl: ControlWidget {
    var body: some ControlWidgetConfiguration {
        chatControl("WriteToInstance", .write, "Write", symbol: "square.and.pencil")
    }
}
