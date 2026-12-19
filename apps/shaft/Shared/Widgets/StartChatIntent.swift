#if os(iOS)
import AppIntents
import SHAFTKit

/// The app supplies how a chat starts; the widget extension only names the action.
struct ChatStartActions: Sendable {
    let start: @MainActor @Sendable (ChatStartRequest) -> Void
}

/// `ChatStart` as Shortcuts shows it: App Intents reads an enum's cases from the target that declares it.
enum ChatStartOption: String, AppEnum {
    case write, dictate, talk

    static let typeDisplayRepresentation: TypeDisplayRepresentation = "How"
    static let caseDisplayRepresentations: [Self: DisplayRepresentation] = [
        .write: "Write", .dictate: "Dictate", .talk: "Talk"
    ]

    var start: ChatStart {
        switch self {
        case .write: .write
        case .dictate: .dictate
        case .talk: .talk
        }
    }
}

/// Opens the app ready to write, dictate or talk: a widget has no text field and no microphone. An intent, not a
/// `shaft://` link: any app or web page can open a link, and none of them may start the microphone.
struct StartChatIntent: AppIntent {
    static let title: LocalizedStringResource = "Talk, dictate or write to an instance"
    static let supportedModes: IntentModes = .foreground(.immediate)
    @available(iOS 27.0, *)
    static let allowedExecutionTargets: IntentExecutionTargets = .main

    @Parameter(title: "How", default: .talk) var start: ChatStartOption
    /// Nil: the chat last open.
    @Parameter(title: "Instance") var instance: InstanceEntity?
    @Dependency private var actions: ChatStartActions

    static var parameterSummary: some ParameterSummary { Summary("\(\.$start) to \(\.$instance)") }

    init() {}

    init(_ start: ChatStartOption, instance: InstanceEntity?) {
        self.start = start
        self.instance = instance
    }

    @MainActor
    func perform() async throws -> some IntentResult {
        actions.start(ChatStartRequest(instance: instance?.id, start: start.start))
        return .result()
    }
}

// As the recording controls: only the app's own process can open the chat and the microphone.
extension StartChatIntent: LiveActivityIntent {}
#endif
