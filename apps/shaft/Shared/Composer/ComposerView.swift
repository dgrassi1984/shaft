#if os(macOS)
import AppKit
#endif
import PhotosUI
import SHAFTKit
import SwiftUI
import UniformTypeIdentifiers
#if canImport(UIKit)
import UIKit
#endif

/// The composer (web-and-api.md, "The web UI"): one glass surface holding the ↩ Reply cards, each with its own answer,
/// the files attached as chips, and the capsule of + (photos, files, a folder to share, paste, and the ways to send), the main field ("Anything else…"
/// once a card waits) and Send, or Stop while a reply runs and nothing waits to be sent (`ComposerAction`). With
/// something to send, a chevron beside Send opens "More ways to send", as on the web: Queue after reply (only while
/// replying) and Next cycle with when that is. On iOS, a long press on Send also opens these choices.
/// 🎙 beside Send dictates into the field (`ComposerDictation`): tap to start and again to stop; its menu (a long press
/// on iOS, a right-click on the Mac) picks English or Italian.
/// The draft (text, cards, files) is the instance's and survives a quit.
struct ComposerView: View {
    /// The tallest the field grows before it scrolls: a third of the visible height.
    let maxHeight: CGFloat
    @Environment(ChatScreenModel.self) private var screen
    @Environment(InstancesStore.self) private var store
    @Environment(FilePreview.self) private var preview
    @Environment(\.openURL) private var openURL
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.scenePhase) private var scenePhase
    /// The composer is as wide as the feed's column above it (Settings → Appearance → Reading width).
    private var readingStyle = ReadingStyle()
    @ScaledMetric(relativeTo: .body) private var scaledDisc: CGFloat = 32
    @State private var textHeight: CGFloat = 40
    @State private var picking = false
    @State private var photos: [PhotosPickerItem] = []
    @State private var importing = false
    /// Folder… where the server Mac's folders cannot be browsed from here (ShareFolderSheet).
    @State private var choosingFolder = false
    /// Folder… is asking whether the server is this Mac: a second click meanwhile opens no second panel.
    @State private var probingFolder = false
    @State private var sending = false
    @State private var stopping = false
    @State private var dictation = ComposerDictation()
    /// Dictation's language with this instance: voice mode's, switched from 🎙's menu (VoicePreferences).
    @State private var dictationLanguage: VoiceLanguage?
    @FocusState private var focusedAnswer: Int?

    /// The button's disc grows with the text, up to what the capsule can hold beside the field at the largest sizes.
    private var disc: CGFloat { min(scaledDisc, 48) }
    private var control: CGFloat { max(44, disc + 12) }
    #if os(iOS)
    /// What keeps one line centred in the capsule: the field's distance from the capsule, and, at the largest text where
    /// a line is taller than the buttons, how far they stand off the capsule's foot to centre on the last line.
    private var lineBox: CGFloat {
        UIFont.preferredFont(forTextStyle: .body).lineHeight + 2 * Design.Composer.textInset
    }
    private var fieldInset: CGFloat { max(Design.Composer.clipInset, (control - lineBox) / 2) }
    private var controlLift: CGFloat { max(0, (lineBox + 2 * fieldInset - control) / 2) }
    #else
    private let controlLift: CGFloat = 0
    #endif
    private var chat: ChatStore { screen.chat }
    private var replying: Bool { chat.feed?.reply != nil }
    private var nextCycle: String { store.row(screen.instance)?.nextCycle ?? "" }
    private var language: VoiceLanguage { dictationLanguage ?? VoicePreferences.language(for: screen.instance) }

    /// A reply the server will not stop leaves the button as an idle Send.
    private var action: ComposerAction {
        ComposerAction.primary(hasContent: !chat.draft.isEmpty, replying: replying && chat.content?.canStop == true)
    }

    var body: some View {
        @Bindable var chat = chat
        VStack(spacing: 0) {
            VStack(spacing: 0) {
                if let label = screen.deckLookingLabel {
                    HStack(spacing: Design.Space.s8) {
                        Label(label, systemImage: "rectangle.on.rectangle")
                            .lineLimit(1)
                        Button { screen.removeDeckLooking() } label: { Image(systemName: "xmark.circle.fill") }
                            .buttonStyle(.plain)
                            .accessibilityLabel(Text("Remove slide context", tableName: "Deck"))
                    }
                    .font(.footnote)
                    .padding(.horizontal, Design.Space.s8)
                    .padding(.vertical, Design.Space.s4)
                    .background(Color.hairline, in: Capsule())
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding([.horizontal, .top], Design.Space.s8)
                }
                if !chat.draft.quotes.isEmpty || !chat.draft.attachments.isEmpty {
                    ScrollView {
                        VStack(spacing: Design.Space.s8) {
                            ForEach(Array(chat.draft.quotes.enumerated()), id: \.offset) { index, _ in
                                // A binding that tolerates the card being gone: a send clears the draft while the
                                // cards are still being drawn (an index binding crashed there).
                                QuoteCard(quote: quoteBinding(index), index: index, focused: $focusedAnswer,
                                          onKey: { key in send(key == .send ? .now : .queue) }) {
                                    chat.removeQuote(at: index)
                                }
                            }
                            if !chat.draft.attachments.isEmpty {
                                ScrollView(.horizontal) {
                                    HStack(spacing: Design.Space.s8) {
                                        ForEach(chat.draft.attachments) { file in DraftChip(file: file) }
                                    }
                                }
                                .scrollIndicators(.hidden)
                            }
                        }
                        .padding([.horizontal, .top], Design.Space.s8)
                    }
                    .frame(maxHeight: maxHeight)
                    .fixedSize(horizontal: false, vertical: true)
                }
                HStack(alignment: .bottom, spacing: 0) {
                    attachMenu.padding(.bottom, controlLift)
                    field($chat.draft.text)
                    dictateButton.padding(.bottom, controlLift)
                    if !chat.draft.isEmpty {
                        moreWaysToSend.padding(.bottom, controlLift)
                    }
                    primaryButton.padding(.bottom, controlLift)
                }
                .motion(Design.Motion.spring, value: chat.draft.isEmpty, reduce: reduceMotion)
            }
            .motion(Design.Motion.spring, value: chat.draft.quotes.count, reduce: reduceMotion)
            // Behind the controls, not around them: a menu opens by morphing the glass it sits in, which took the
            // whole composer with it.
            .background {
                Color.clear.glassSurface(in: RoundedRectangle(cornerRadius: Design.Radius.composer, style: .continuous))
            }
        }
        .frame(maxWidth: readingStyle.measure)
        .padding(.horizontal, Design.Space.gutter)
        .padding(.vertical, Design.Space.s8)
        .frame(maxWidth: .infinity)
        .photosPicker(isPresented: $picking, selection: $photos, maxSelectionCount: 10,
                      matching: .any(of: [.images, .videos]))
        .onChange(of: photos) { _, items in
            guard !items.isEmpty else { return }
            Task {
                _ = await ItemImport.attach(items, to: chat)
                photos = []
            }
        }
        .fileImporter(isPresented: $importing, allowedContentTypes: [.item], allowsMultipleSelection: true) { result in
            if case .success(let urls) = result {
                for url in urls { chat.attach(fileAt: url) }
            }
        }
        .sheet(isPresented: $choosingFolder) { ShareFolderSheet(chat: chat, instance: screen.instance) }
        .onChange(of: picking || importing || choosingFolder) { _, covered in screen.composerCovered = covered }
        .onDisappear { screen.composerCovered = false }
        .onChange(of: screen.dismissRequest) {
            picking = false
            importing = false
            choosingFolder = false
        }
        .onChange(of: screen.sendRequest) { _, mode in
            guard let mode else { return }
            screen.sendRequest = nil
            send(mode)
        }
        // The field exists by now, so the request is not absorbed as already handled.
        .onChange(of: screen.focusComposerOnOpen, initial: true) { _, open in
            guard open else { return }
            screen.focusComposerOnOpen = false
            screen.focusComposerRequest += 1
        }
        .onChange(of: screen.focusQuoteRequest) { _, index in
            guard let index else { return }
            focusedAnswer = index
            screen.focusQuoteRequest = nil
        }
        .onChange(of: chat.draft.text) { _, text in dictation.draftChanged(to: text) }
        .onChange(of: screen.dictateRequest) { toggleDictation() }
        .onChange(of: dictation.isActive, initial: false) { _, active in
            active ? ScreenAwake.shared.hold("dictation") : ScreenAwake.shared.release("dictation")
        }
        #if DEBUG
        .onAppear { ComposerDictation.shown = dictation }
        #endif
        // The microphone never runs on behind you: not in the background, not for a chat no longer on show.
        .onChange(of: scenePhase) { _, phase in
            if phase == .background { Task { await dictation.stop() } }
        }
        .onChange(of: ObjectIdentifier(chat)) { Task { await dictation.stop() } }
        .onDisappear {
            ScreenAwake.shared.release("dictation")
            Task { await dictation.stop() }
        }
        .alert("Dictation", isPresented: problemShown, presenting: dictation.problem) { problem in
            switch problem.fix {
            case .openSettings:
                Button("Open Settings") { if let url = VoiceSystemSettings.url { openURL(url) } }
            case .downloadModel(let model):
                Button("Download") { Task { await dictation.download(model, chat: chat) } }
            case nil:
                EmptyView()
            }
            Button("Cancel", role: .cancel) {}
        } message: { problem in
            Text(problem.message)
        }
    }

    private var problemShown: Binding<Bool> {
        Binding(get: { dictation.problem != nil }, set: { if !$0 { dictation.problem = nil } })
    }

    /// What the empty field says: that it listens, or that the speech model is on its way.
    private var placeholder: String {
        switch dictation.phase {
        case .listening, .starting:
            return String(localized: "Listening…")
        case .downloading(let model):
            let done = VoiceModelDownload.shared.fraction.map { " \(Int(($0 * 100).rounded()))%" } ?? ""
            return String(localized: "Downloading the \(VoiceLabels.language(model)) speech model…\(done)")
        case .idle:
            return !chat.draft.quotes.isEmpty ? String(localized: "Anything else…")
                : String(localized: "Message \(screen.instance)")
        }
    }

    private func field(_ text: Binding<String>) -> some View {
        ComposerTextView(text: text, height: $textHeight, placeholder: placeholder,
                         maxHeight: maxHeight, focusRequest: screen.focusComposerRequest,
                         onKey: { key in send(key == .send ? .now : .queue) },
                         onPaste: { providers in
                             Task { _ = await ItemImport.attach(providers, to: chat) }
                         })
            .frame(height: textHeight)
            #if os(iOS)
            .composerFieldEdges()
            .padding(.vertical, fieldInset)
            #else
            .clipped()
            #endif
    }

    private var attachMenu: some View {
        Menu {
            Button { picking = true } label: { Label("Photos", systemImage: "photo.on.rectangle") }
            Button { importing = true } label: { Label("Files", systemImage: "doc") }
            Button(action: addFolder) { Label("Folder…", systemImage: "folder.badge.plus") }
            PasteButton(supportedContentTypes: [.image, .data]) { providers in
                Task { _ = await ItemImport.attach(providers, to: chat) }
            }
            Divider()
            sendModes.disabled(chat.draft.isEmpty || sending)
        } label: {
            Image(systemName: "plus")
                .font(.body.weight(.medium))
                .dynamicTypeSize(...DynamicTypeSize.accessibility1)
                .foregroundStyle(Color.textSecondary)
                .frame(width: control, height: control)
                .contentShape(Rectangle())
        }
        .iconMenu()
        .accessibilityLabel("Attach files")
        .accessibilityHint("Also Queue after reply and Next cycle")
    }

    /// Folder… (+ menu): share a folder with the instance, read-only, and name it in the message as shared/<label>/.
    /// The server's own Mac (whatever address it is paired at: LocalServer) picks it in the open panel; anywhere else the
    /// folder is on another machine, so ShareFolderSheet offers the folders already shared and a server path.
    private func addFolder() {
        #if os(macOS)
        guard !probingFolder else { return }
        probingFolder = true
        Task {
            let here = await store.serverIsThisMac()
            probingFolder = false
            guard here else {
                choosingFolder = true
                return
            }
            let panel = NSOpenPanel()
            panel.canChooseDirectories = true
            panel.canChooseFiles = false
            panel.allowsMultipleSelection = true
            panel.canCreateDirectories = false
            panel.prompt = String(localized: "Share")
            panel.message = String(localized: "Choose folders \(screen.instance) may read. It can never change them.")
            let chat = chat
            panel.begin { response in
                guard response == .OK, !panel.urls.isEmpty else { return }
                Task { await chat.shareFolders(panel.urls.map(\.path)) }
            }
        }
        #else
        choosingFolder = true
        #endif
    }

    /// 🎙: tap starts dictating (stop while it listens); its menu picks the language.
    private var dictateButton: some View {
        Group {
            #if os(macOS)
            Button(action: toggleDictation) { dictateFace }
                .buttonStyle(.plain)
                .contextMenu { languageChoices }
            #else
            Menu { languageChoices } label: { dictateFace } primaryAction: { toggleDictation() }
                .iconMenu()
            #endif
        }
        .disabled(sending)
        .help(dictation.isActive ? "Stop dictation" : "Dictate in \(VoiceLabels.language(language))")
        .accessibilityLabel(dictation.isActive ? "Stop dictation" : "Dictate")
        .accessibilityValue(VoiceLabels.language(language))
        #if os(macOS)
        .accessibilityHint("Right-click to dictate in another language")
        #else
        .accessibilityHint("Touch and hold to dictate in another language")
        #endif
    }

    @ViewBuilder
    private var dictateFace: some View {
        Group {
            switch dictation.phase {
            case .starting, .downloading:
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
        .frame(width: control, height: control)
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

    private func toggleDictation() {
        Task { await dictation.toggle(chat: chat, language: language) }
    }

    /// Remembered for the instance, as voice mode's EN/IT is; dictating already, it goes on in the new language.
    private func switchLanguage(to new: VoiceLanguage) {
        guard new != language else { return }
        VoicePreferences.setLanguage(new, for: screen.instance)
        dictationLanguage = new
        guard dictation.isActive else { return }
        Task { await dictation.start(chat: chat, language: new) }
    }

    private var moreWaysToSend: some View {
        Menu {
            sendModes
        } label: {
            Image(systemName: "chevron.up")
                .font(.body.weight(.medium))
                .dynamicTypeSize(...DynamicTypeSize.accessibility1)
                .foregroundStyle(Color.textSecondary)
                .frame(width: control, height: control)
                .contentShape(Rectangle())
        }
        .iconMenu()
        .disabled(sending)
        .accessibilityLabel("More ways to send")
        .help("More ways to send")
    }

    @ViewBuilder
    private var primaryButton: some View {
        Group {
            switch action {
            case .send: sendButton
            case .stop: stopButton
            }
        }
        .frame(width: control, height: control)
        .motion(Design.Motion.spring, value: action, reduce: reduceMotion)
    }

    private var sendButton: some View {
        Group {
            #if os(macOS)
            Button {
                send(.now)
            } label: {
                buttonFace("arrow.up", on: !chat.draft.isEmpty)
            }
            .buttonStyle(.plain)
            #else
            Menu {
                sendModes
            } label: {
                buttonFace("arrow.up", on: !chat.draft.isEmpty)
            } primaryAction: {
                send(.now)
            }
            .iconMenu()
            #endif
        }
        .disabled(chat.draft.isEmpty || sending)
        .help("Return sends · Shift-Return new line · ⌘-Return queues after the reply")
        .accessibilityLabel(replying ? "Send now, during its reply" : "Send")
        #if os(macOS)
        .accessibilityHint("Use More ways to send for Queue after reply and Next cycle")
        #else
        .accessibilityHint("Touch and hold for Queue after reply and Next cycle")
        #endif
    }

    private var stopButton: some View {
        Button {
            stopping = true
            Task {
                await chat.stopReply()
                stopping = false
            }
        } label: {
            buttonFace("stop.fill", on: true)
        }
        .buttonStyle(.plain)
        .disabled(stopping)
        .accessibilityLabel("Stop the reply")
    }

    /// The accent's disc when the button has something to do; a quiet one with nothing to send.
    private func buttonFace(_ symbol: String, on: Bool) -> some View {
        Image(systemName: symbol)
            .font(.footnote.weight(.bold))
            .dynamicTypeSize(...DynamicTypeSize.accessibility1)
            .foregroundStyle(on ? Color.onAccent : Color.textTertiary)
            .frame(width: disc, height: disc)
            .background(on ? Color.brand : Color.hairline, in: Circle())
            .frame(width: control, height: control)
            .contentShape(Rectangle())
    }

    @ViewBuilder
    private var sendModes: some View {
        if replying {
            Button { send(.queue) } label: {
                Label("Queue after reply", systemImage: "text.line.last.and.arrowtriangle.forward")
                Text("Sent when this reply ends")
            }
        }
        Button { send(.background) } label: {
            Label("Next cycle", systemImage: "moon")
            if !nextCycle.isEmpty { Text(NextCycleHint.short(nextCycle)) }
        }
    }

    private func quoteBinding(_ index: Int) -> Binding<Quote> {
        Binding(get: { chat.draft.quotes.indices.contains(index) ? chat.draft.quotes[index] : Quote(quote: "") },
                set: { if chat.draft.quotes.indices.contains(index) { chat.draft.quotes[index] = $0 } })
    }

    private func send(_ mode: SendMode) {
        // A folder from Folder… still on its way into the draft goes with this message, never with the next.
        guard !chat.draft.isEmpty, !sending, !chat.sharingFolders else { return }
        sending = true
        let looking = screen.deckLooking
        #if os(macOS)
        // Sent from a card's answer, whose card goes with the send: the keyboard stays in the composer.
        if focusedAnswer != nil { screen.focusComposerRequest += 1 }
        #endif
        Task {
            // What is sent is what the field shows: dictation stops first, its last words kept.
            await dictation.stop()
            await chat.send(mode: mode, looking: looking)
            sending = false
        }
    }
}

#if os(iOS)
private extension View {
    /// A field scrolled past its height: the line at its edge dissolves in `textInset`, which is empty at rest, and
    /// stops short of the capsule.
    func composerFieldEdges() -> some View {
        mask {
            VStack(spacing: 0) {
                LinearGradient(colors: [.clear, .black], startPoint: .top, endPoint: .bottom)
                    .frame(height: Design.Composer.textInset)
                Color.black
                LinearGradient(colors: [.black, .clear], startPoint: .top, endPoint: .bottom)
                    .frame(height: Design.Composer.textInset)
            }
        }
    }
}
#endif

/// A ↩ Reply card: the quoted text (tap: expand or collapse), ×, and its own answer field.
struct QuoteCard: View {
    @Binding var quote: Quote
    let index: Int
    var focused: FocusState<Int?>.Binding
    /// Return in the answer (a computer's keyboard): sends, as in the main field.
    var onKey: (ComposerKey) -> Void = { _ in }
    var remove: () -> Void
    @State private var expanded = false
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(ChatScreenModel.self) private var screen
    #if os(iOS)
    @State private var answerHeight: CGFloat = 40
    @State private var answerFocused = false
    @State private var focusRequest = 0
    #endif

    private var source: Text? {
        if let card = quote.card {
            if let title = screen.pinnedCardTitle(card) { return Text("from the card «\(title)»") }
            return Text("from a card")
        }
        return quote.doc.isEmpty ? nil : Text("from \(quote.doc)")
    }

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            HStack(alignment: .top, spacing: Design.Space.s4) {
                Button {
                    withAnimation(reduceMotion ? nil : Design.Motion.spring) { expanded.toggle() }
                } label: {
                    VStack(alignment: .leading, spacing: 2) {
                        if let source {
                            source.font(Design.Text.metadata).foregroundStyle(Color.textSecondary)
                        }
                        Text(quote.quote)
                            .font(.callout)
                            .foregroundStyle(Color.textSecondary)
                            .lineLimit(expanded ? nil : 2)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .padding(.leading, Design.Space.s8)
                            .overlay(alignment: .leading) { AccentBar() }
                    }
                    .frame(minHeight: 44)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel("Quote: \(quote.quote)")
                .accessibilityValue(source ?? Text(""))
                .accessibilityHint(expanded ? "Collapses it" : "Expands it")
                Button(action: remove) {
                    Image(systemName: "xmark").font(.footnote).foregroundStyle(Color.textSecondary).touchTarget()
                }
                .buttonStyle(.plain)
                .accessibilityLabel("Remove this quote")
            }
            #if os(iOS)
            ComposerTextView(text: $quote.answer, height: $answerHeight, focused: $answerFocused,
                             placeholder: String(localized: "Your answer to this"), maxHeight: 140,
                             focusRequest: focusRequest, onKey: onKey,
                             onPaste: { providers in Task { _ = await ItemImport.attach(providers, to: screen.chat) } })
                .frame(height: answerHeight)
                .composerFieldEdges()
                .padding(.vertical, Design.Composer.clipInset)
                .onChange(of: focused.wrappedValue, initial: true) { _, value in
                    if value == index { focusRequest += 1 }
                }
                .onChange(of: answerFocused) { _, value in
                    if value { focused.wrappedValue = index }
                    else if focused.wrappedValue == index { focused.wrappedValue = nil }
                }
                .padding(Design.Space.s4)
                .background(Color.canvas, in: RoundedRectangle(cornerRadius: Design.Radius.card, style: .continuous))
                .accessibilityLabel("Answer to quote \(index + 1)")
            #else
            TextField("Your answer to this", text: $quote.answer, axis: .vertical)
                .lineLimit(1...6)
                .focused(focused, equals: index)
                #if os(macOS)
                // The main field's keys (web-and-api.md): Return sends, Shift- or Option-Return is a new line,
                // Cmd-Return queues after the reply.
                .onKeyPress(.return, phases: .down) { press in
                    if press.modifiers.contains(.command) {
                        onKey(.queue)
                    } else if press.modifiers.contains(.shift) || press.modifiers.contains(.option) {
                        quote.answer += "\n"
                    } else {
                        onKey(.send)
                    }
                    return .handled
                }
                #endif
                .padding(Design.Space.s4)
                .background(Color.canvas, in: RoundedRectangle(cornerRadius: Design.Radius.card, style: .continuous))
                .accessibilityLabel("Answer to quote \(index + 1)")
            #endif
        }
        .padding(Design.Space.s8)
        .elevatedBlock()
    }
}

/// A file attached to the draft, with ×.
struct DraftChip: View {
    let file: DraftAttachment
    @Environment(ChatScreenModel.self) private var screen
    @Environment(FilePreview.self) private var preview

    var body: some View {
        HStack(spacing: 0) {
            Button {
                if let url = screen.chat.fileURL(of: file) { preview.open(local: url) }
            } label: {
                FileChip(name: file.name, bytes: file.bytes)
            }
            .buttonStyle(.plain)
            Button { screen.chat.removeAttachment(file.id) } label: {
                Image(systemName: "xmark.circle.fill").foregroundStyle(Color.textSecondary).touchTarget()
            }
            .buttonStyle(.plain)
            .accessibilityLabel("Remove \(file.name)")
        }
    }
}
