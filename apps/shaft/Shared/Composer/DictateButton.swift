import SHAFTKit
import SwiftUI

/// 🎙 beside a field: a tap starts dictating into it and a second one stops; its menu (a long press on iOS, a
/// right-click on the Mac) picks English or Italian, remembered for the instance as voice mode's EN/IT is. The field's
/// `FieldDictation` says what ends it.
struct DictateButton: View {
    let dictation: FieldDictation
    @Binding var text: String
    private let instance: String
    private let startsAtOnce: Bool
    @State private var appeared = false
    /// The side of its square: the composer's own, else a finger's target on iOS and a compact control on the Mac.
    var side: CGFloat
    @AppStorage private var language: VoiceLanguage
    @Environment(InstancesStore.self) private var store: InstancesStore?
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.openURL) private var openURL
    @Environment(\.pageChrome) private var pageChrome
    #if os(iOS)
    @Environment(\.scenePhase) private var scenePhase
    #endif

    #if os(macOS)
    static let compactSide: CGFloat = 24
    #else
    static let compactSide: CGFloat = 44
    #endif

    /// `instance`: whose language it uses.
    init(_ dictation: FieldDictation, text: Binding<String>, instance: String, side: CGFloat = Self.compactSide,
         startsAtOnce: Bool = false) {
        self.dictation = dictation
        _text = text
        self.instance = instance
        self.side = side
        self.startsAtOnce = startsAtOnce
        _language = AppStorage(wrappedValue: .en, VoicePreferences.languageKey(instance))
    }

    var body: some View {
        Group {
            #if os(macOS)
            Button(action: toggle) { face }
                .buttonStyle(.plain)
                .contextMenu { languageChoices }
            #else
            Menu { languageChoices } label: { face } primaryAction: { toggle() }
                .iconMenu()
            #endif
        }
        .help(dictation.phase == .refining ? "Refining dictation…"
              : dictation.isActive ? "Stop dictation" : "Dictate in \(VoiceLabels.language(language))")
        .accessibilityLabel(dictation.phase == .refining ? "Refining dictation"
                            : dictation.isActive ? "Stop dictation" : "Dictate")
        .accessibilityValue(VoiceLabels.language(language))
        #if os(macOS)
        .accessibilityHint("Right-click to dictate in another language")
        #else
        .accessibilityHint("Touch and hold to dictate in another language")
        #endif
        .onChange(of: text) { _, text in dictation.textChanged(to: text) }
        #if os(iOS)
        // Not on the Mac, where a window covered by another app's counts as the background (MacPresence): dictation
        // stopped when you looked at something else (2026-12-11).
        .onChange(of: scenePhase) { _, phase in
            if phase == .background { dictation.enteredBackground() }
        }
        #endif
        .onAppear {
            if pageChrome != .hidden { dictation.shown() }
            guard !appeared else { return }
            appeared = true
            if startsAtOnce, dictation.phase == .idle { toggle() }
        }
        .onDisappear { if pageChrome != .hidden { dictation.gone() } }
        // The chat behind another tab keeps its place but not its button on screen: the window's capsule stops it then.
        .onChange(of: pageChrome) { _, chrome in if chrome == .hidden { dictation.gone() } else { dictation.shown() } }
        .alert("Dictation", isPresented: problemShown, presenting: dictation.problem) { problem in
            switch problem.fix {
            case .openSettings(let settings):
                Button("Open Settings") { if let url = settings.url { openURL(url) } }
            case .downloadModel(let model):
                Button("Download") {
                    Task { await dictation.download(model, into: $text, client: store?.client, instance: instance) }
                }
            case nil:
                if dictation.canRetry { Button("Retry") { dictation.retry() } }
            }
            Button("Cancel", role: .cancel) { dictation.dismissProblem() }
        } message: { problem in
            Text(problem.message)
        }
    }

    private var problemShown: Binding<Bool> {
        Binding(get: { dictation.problem != nil }, set: { if !$0, !dictation.canRetry { dictation.dismissProblem() } })
    }

    @ViewBuilder
    private var face: some View {
        Group {
            switch dictation.phase {
            case .starting, .downloading, .refining:
                ProgressView().controlSize(.small)
            case .listening:
                Image(systemName: "waveform")
                    .font(.body.weight(.medium))
                    .foregroundStyle(Color.brand)
                    .symbolEffect(.variableColor.iterative, isActive: !reduceMotion)
            case .idle:
                Image(systemName: "mic")
                    .font(.body.weight(.medium))
                    .foregroundStyle(Color.textSecondary)
            }
        }
        .dynamicTypeSize(...DynamicTypeSize.accessibility1)
        .frame(width: side, height: side)
        .contentShape(Rectangle())
    }

    @ViewBuilder
    private var languageChoices: some View {
        ForEach(VoiceLanguage.allCases, id: \.self) { choice in
            Button {
                switchLanguage(to: choice)
            } label: {
                if choice == language {
                    Label(VoiceLabels.language(choice), systemImage: "checkmark")
                } else {
                    Text(VoiceLabels.language(choice))
                }
            }
        }
    }

    private func toggle() {
        Task { await dictation.toggle($text, language: language, client: store?.client, instance: instance) }
    }

    /// Dictating already, it goes on in the new language.
    private func switchLanguage(to new: VoiceLanguage) {
        guard new != language else { return }
        language = new
        guard dictation.isActive else { return }
        Task { await dictation.start($text, language: new, client: store?.client, instance: instance) }
    }
}
