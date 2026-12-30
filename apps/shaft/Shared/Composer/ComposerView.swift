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
/// the files attached as chips, the main field at its whole width ("Anything else…" once a card waits) and, on a row
/// under it, + (photos, the camera on iPhone and iPad, files, a folder to share, paste, the model and the ways to send),
/// the model that answers, 🎙 and Send, or Stop while a reply runs and nothing waits to be sent (`ComposerAction`). With something to send, a chevron beside Send opens "More
/// ways to send", as on the web: Queue after reply (only while replying) and Next cycle with when that is. On iOS, a
/// long press on Send also opens these choices.
/// 🎙 (`DictateButton`) beside Send dictates into the field, and each card's own into its answer.
/// The draft (text, cards, files) is the instance's and survives a quit.
struct ComposerView: View {
    /// The tallest the field grows before it scrolls: a third of the visible height.
    let maxHeight: CGFloat
    @Environment(ChatScreenModel.self) private var screen
    @Environment(InstancesStore.self) private var store
    @Environment(FilePreview.self) private var preview
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    /// The composer is as wide as the feed's column above it (Settings → Appearance → Reading width).
    private var readingStyle = ReadingStyle()
    @ScaledMetric(relativeTo: .body) private var scaledDisc: CGFloat = 32
    @State private var textHeight: CGFloat = 40
    @State private var picking = false
    @State private var pickingModel = false
    #if os(iOS)
    @Environment(\.horizontalSizeClass) private var sizeClass
    #endif
    @State private var photos: [PhotosPickerItem] = []
    #if os(iOS)
    @State private var shooting = false
    @State private var cameraDenied = false
    #endif
    @State private var importing = false
    #if os(macOS)
    @Environment(\.sharedWindow) private var sharedWindow
    @State private var choosingWindow = false
    #endif
    /// Folder… where the server Mac's folders cannot be browsed from here (ShareFolderSheet).
    @State private var choosingFolder = false
    /// Folder… is asking whether the server is this Mac: a second click meanwhile opens no second panel.
    @State private var probingFolder = false
    @State private var sending = false
    @State private var stopping = false
    @State private var pendingSend = PendingDictationSend()
    @FocusState private var focusedAnswer: Int?
    #if os(iOS)
    @State private var composerFocused = false
    #endif

    /// Floor for the Send refinement budget, which includes the 300 ms audio tail.
    private static let sendRefinementTimeout: Duration = .seconds(4)

    /// The button's disc grows with the text, up to what the row under the field can hold at the largest sizes.
    private var disc: CGFloat { min(scaledDisc, 48) }
    private var control: CGFloat { max(44, disc + 12) }
    private var cameraCovering: Bool {
        #if os(iOS)
        shooting
        #else
        false
        #endif
    }
    private var chat: ChatStore { screen.chat }
    private var compactModelPicker: Bool {
        #if os(iOS)
        UIDevice.current.userInterfaceIdiom == .phone || sizeClass == .compact
        #else
        false
        #endif
    }

    private var modelPick: ChatModelPick? { chat.content?.chat?.modelOnce ?? chat.content?.chat?.model }
    private var modelName: String {
        if let modelPick { return modelPick.name }
        // The row's says where it runs first ("cloud claude-sonnet-5"); a model's own name has no space.
        return store.row(screen.instance)?.model.split(separator: " ").last.map(String.init) ?? ""
    }

    private var modelSupported: Bool { chat.content?.canReopen != nil }

    /// The model that answers next, by name, under the field: it takes what the other controls leave it, up to 150 pt.
    @ViewBuilder
    private var modelButton: some View {
        if modelSupported {
            Button { pickingModel = true } label: {
                Text(modelName)
                    .font(.footnote)
                    .foregroundStyle(Color.textSecondary)
                    .lineLimit(1)
                    .truncationMode(.middle)
                    .frame(maxWidth: 150, minHeight: control, alignment: .trailing)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .help("Choose the model for this chat")
            .accessibilityLabel("Choose the model for this chat")
            .accessibilityValue(modelName)
            .padding(.trailing, Design.Space.s4)
        }
    }

    private func modelChip(_ pick: ChatModelPick) -> some View {
        let name = [pick.name, pick.effort].compactMap { $0 }.joined(separator: " · ")
        return HStack(spacing: Design.Space.s8) {
            Text(pick.once == true ? "\(name) — next message" : "\(name) — this conversation")
                .lineLimit(1)
            Button {
                Task { await chat.setModel("", effort: "", once: pick.once == true) }
            } label: {
                Image(systemName: "xmark.circle.fill")
                    .padding(Design.Space.s12).contentShape(Rectangle()).padding(-Design.Space.s12)  // a finger's width
            }
                .buttonStyle(.plain)
                .accessibilityLabel("Remove the model choice")
        }
        .font(.footnote)
        .padding(.horizontal, Design.Space.s8)
        .padding(.vertical, Design.Space.s4)
        .background(Color.hairline, in: Capsule())
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding([.horizontal, .top], Design.Space.s8)
    }

    /// The chat's, not this view's: on the Mac it goes on while another chat is on show.
    private var dictation: FieldDictation { .of(chat) }
    private var chatDictationPhase: DictationSendPhase {
        switch FieldDictation.active(in: chat)?.phase {
        case .listening: .listening
        case .refining: .refining
        case .idle, .starting, .downloading, nil: .idle
        }
    }
    private var refiningInChat: Bool { chatDictationPhase == .refining }
    private var refiningToSend: Bool { pendingSend.isWaiting || (sending && refiningInChat) }
    private var canSendPendingDictation: Bool {
        FieldDictation.hasPendingAudio(in: chat)
    }
    private var replying: Bool { chat.feed?.reply != nil }
    private var nextCycle: String { store.row(screen.instance)?.nextCycle ?? "" }
    private var draftText: Binding<String> {
        let chat = chat
        return Binding(get: { chat.draft.text }, set: { text in
            guard chat.draft.text != text else { return }
            if !text.isEmpty {
                chat.prepareTyped(chat.draft.text.isEmpty ? .firstCharacter : .edit,
                                  speaking: screen.showVoice || FieldDictation.active(in: chat) != nil)
            }
            chat.draft.text = text
            FieldDictation.noteEdit(in: chat, text: text)
        })
    }

    /// A reply the server will not stop leaves the button as an idle Send.
    private var action: ComposerAction {
        ComposerAction.primary(hasContent: !chat.draft.isEmpty || canSendPendingDictation,
                               replying: replying && chat.content?.canStop == true)
    }

    var body: some View {
        VStack(spacing: 0) {
            VStack(spacing: 0) {
                if let modelPick { modelChip(modelPick) }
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
                if refiningInChat {
                    HStack(spacing: Design.Space.s8) {
                        ProgressView().controlSize(.mini)
                        Text("Refining…")
                            .foregroundStyle(Color.textSecondary)
                    }
                    .font(Design.Text.pill)
                    .padding(.horizontal, Design.Space.s12)
                    .padding(.vertical, Design.Space.s4)
                    .background(Color.hairline, in: Capsule())
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding([.horizontal, .top], Design.Space.s8)
                    .accessibilityElement(children: .combine)
                }
                if !chat.draft.quotes.isEmpty || !chat.draft.attachments.isEmpty {
                    ScrollView {
                        VStack(spacing: Design.Space.s8) {
                            ForEach(Array(chat.draft.quotes.enumerated()), id: \.offset) { index, _ in
                                // A binding that tolerates the card being gone: a send clears the draft while the
                                // cards are still being drawn (an index binding crashed there).
                                QuoteCard(quote: quoteBinding(index), index: index, focused: $focusedAnswer, sending: sending,
                                          onKey: { key in send(key == .send ? .now : .queue) }) {
                                    // The cards after it take its place: a card's dictation would write into the next.
                                    FieldDictation.stopAnswers(in: chat)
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
                // The text has the composer's whole width, the controls a row of their own under it: beside it they
                // wrapped a long message early and left an empty band over themselves (2026-12-18).
                field(draftText)
                HStack(spacing: 0) {
                    attachMenu
                    Spacer(minLength: 0)
                    modelButton
                    DictateButton(dictation, text: draftText, instance: screen.instance, side: control)
                        .id(ObjectIdentifier(dictation))         // another chat's is another button
                        .disabled(sending)
                    if !chat.draft.isEmpty {
                        moreWaysToSend
                    }
                    primaryButton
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
        .photosPicker(isPresented: $picking, selection: $photos, maxSelectionCount: Draft.photoSelectionLimit,
                      matching: .any(of: [.images, .videos]))
        .onChange(of: photos) { _, items in
            guard !items.isEmpty else { return }
            UXLog.shared.record(.compose, "attach", ["kind": .word("photo")])
            Task {
                _ = await ItemImport.attach(items, to: chat)
                photos = []
            }
        }
        #if os(iOS)
        .composerCamera(shooting: $shooting, denied: $cameraDenied, chat: chat)
        #endif
        .fileImporter(isPresented: $importing, allowedContentTypes: [.item], allowsMultipleSelection: true) { result in
            if case .success(let urls) = result, !urls.isEmpty {
                UXLog.shared.record(.compose, "attach", ["kind": .word("file")])
                for url in urls { chat.attach(fileAt: url) }
            }
        }
        #if os(macOS)
        .sheet(isPresented: $choosingWindow) {
            if let sharedWindow { ShareWindowSheet(shared: sharedWindow, instance: screen.instance, client: store.client) }
        }
        .onChange(of: choosingWindow) { screen.composerCovered = choosingWindow }
        #endif
        .sheet(isPresented: $choosingFolder) { ShareFolderSheet(chat: chat, instance: screen.instance) }
        .popover(isPresented: Binding(get: { pickingModel && !compactModelPicker },
                                      set: { if !$0 && !compactModelPicker { pickingModel = false } })) {
            ModelPickerView(chat: chat).frame(width: 440, height: 480)
        }
        .sheet(isPresented: Binding(get: { pickingModel && compactModelPicker },
                                    set: { if !$0 && compactModelPicker { pickingModel = false } })) {
            ModelPickerView(chat: chat)
                .sheetFrame()
                .presentationDetents([.medium, .large])
        }
        .onChange(of: screen.modelRequest) { if modelSupported { pickingModel = true } }
        .onChange(of: picking || importing || choosingFolder || cameraCovering || pickingModel) { _, covered in
            screen.composerCovered = covered
        }
        .onDisappear { screen.composerCovered = false }
        .onChange(of: screen.dismissRequest) {
            picking = false
            importing = false
            choosingFolder = false
            pickingModel = false
            #if os(iOS)
            shooting = false
            #endif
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
        .onChange(of: screen.dictateRequest) { dictateFromMenu() }
        #if DEBUG
        .onChange(of: ObjectIdentifier(chat), initial: true) { FieldDictation.composer = dictation }
        #endif
    }

    /// What the empty field says: that it listens, or that the speech model is on its way.
    private var placeholder: String {
        switch dictation.phase {
        case .listening, .starting:
            return String(localized: "Listening…")
        case .downloading(let model):
            let done = VoiceModelDownload.shared.fraction.map { " \(Int(($0 * 100).rounded()))%" } ?? ""
            return String(localized: "Downloading the \(VoiceLabels.language(model)) speech model…\(done)")
        case .refining:
            return String(localized: "Refining…")
        case .idle:
            return !chat.draft.quotes.isEmpty ? String(localized: "Anything else…")
                : String(localized: "Message \(screen.instance)")
        }
    }

    private func field(_ text: Binding<String>) -> some View {
        #if os(iOS)
        ComposerTextView(text: text, height: $textHeight, focused: $composerFocused, placeholder: placeholder,
                         maxHeight: maxHeight, focusRequest: screen.focusComposerRequest,
                         onKey: sendKey, onPaste: paste)
            .onChange(of: composerFocused) { _, focused in
                if focused {
                    UXLog.shared.record(.compose, "focus")
                    chat.prepareTyped(.focus, speaking: screen.showVoice || FieldDictation.active(in: chat) != nil)
                }
            }
            .frame(height: textHeight)
            .composerFieldEdges()
            .padding(.top, Design.Space.s8)
        #else
        ComposerTextView(text: text, height: $textHeight, placeholder: placeholder,
                         maxHeight: maxHeight, focusRequest: screen.focusComposerRequest,
                         onKey: sendKey, onPaste: { providers in
                             Task { _ = await ItemImport.attach(providers, to: chat) }
                         })
            .frame(height: textHeight)
            .clipped()
        #endif
    }

    private func sendKey(_ key: ComposerKey) { send(key == .send ? .now : .queue) }

    private func paste(_ providers: [NSItemProvider]) {
        guard !providers.isEmpty else { return }
        UXLog.shared.record(.compose, "attach", ["kind": .word("paste")])
        Task { _ = await ItemImport.attach(providers, to: chat) }
    }

    private var attachMenu: some View {
        Menu {
            Button { picking = true } label: { Label("Photos", systemImage: "photo.on.rectangle") }
            #if os(iOS)
            if CameraAccess.isAvailable {
                Button(action: takePhoto) { Label("Take Photo", systemImage: "camera") }
            }
            #endif
            Button { importing = true } label: { Label("Files", systemImage: "doc") }
            Button(action: addFolder) { Label("Folder…", systemImage: "folder.badge.plus") }
            #if os(macOS)
            if let sharedWindow {
                if sharedWindow.session?.instance == screen.instance {
                    Button { sharedWindow.stop() } label: { Label("Stop Sharing the Window", systemImage: "eye.slash") }
                } else {
                    Button { choosingWindow = true } label: { Label("Share a Window…", systemImage: "macwindow.badge.plus") }
                }
            }
            #endif
            PasteButton(supportedContentTypes: [.image, .data]) { providers in
                paste(providers)
            }
            if modelSupported { Button { pickingModel = true } label: { Label("Model…", systemImage: "cpu") } }
            Divider()
            sendModes.disabled((chat.draft.isEmpty && !canSendPendingDictation) || sending)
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
        .accessibilityHint("Also Model, Queue after reply and Next cycle")
    }

    #if os(iOS)
    /// Ask for camera access before presenting the camera; offer Settings when access is off.
    private func takePhoto() {
        Task {
            if await CameraAccess.request() {
                shooting = true
            } else {
                cameraDenied = true
            }
        }
    }
    #endif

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
                UXLog.shared.record(.compose, "attach", ["kind": .word("folder")])
                Task { await chat.shareFolders(panel.urls.map(\.path)) }
            }
        }
        #else
        choosingFolder = true
        #endif
    }

    /// Chat → Dictate: into the card's answer that has the keyboard (QuoteCard), else into the main field.
    private func dictateFromMenu() {
        guard focusedAnswer == nil else { return }
        Task {
            await dictation.toggle(draftText, language: VoicePreferences.language(for: screen.instance),
                                   client: store.client, instance: screen.instance)
        }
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
                if refiningToSend {
                    refiningButtonFace
                } else {
                    buttonFace("arrow.up", on: !chat.draft.isEmpty)
                }
            }
            .buttonStyle(.plain)
            #else
            Menu {
                sendModes
            } label: {
                if refiningToSend {
                    refiningButtonFace
                } else {
                    buttonFace("arrow.up", on: !chat.draft.isEmpty)
                }
            } primaryAction: {
                send(.now)
            }
            .iconMenu()
            #endif
        }
        .disabled((chat.draft.isEmpty && !canSendPendingDictation) || sending)
        .help("Return sends · Shift-Return new line · ⌘-Return queues after the reply")
        .accessibilityLabel(refiningToSend ? "Refining…"
                            : replying ? "Send now, during its reply" : "Send")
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

    private var refiningButtonFace: some View {
        ProgressView()
            .controlSize(.small)
            .tint(Color.onAccent)
            .frame(width: disc, height: disc)
            .background(Color.brand, in: Circle())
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

    /// Of this chat, whichever is on show when it is written to (a card's dictation holds it).
    private func quoteBinding(_ index: Int) -> Binding<Quote> {
        let chat = chat
        return Binding(get: { chat.draft.quotes.indices.contains(index) ? chat.draft.quotes[index] : Quote(quote: "") },
                       set: { quote in
                           guard chat.draft.quotes.indices.contains(index) else { return }
                           let changed = chat.draft.quotes[index].answer != quote.answer
                           chat.draft.quotes[index] = quote
                           if changed { FieldDictation.noteEdit(in: chat, answer: index, text: quote.answer) }
                       })
    }

    private func send(_ mode: SendMode) {
        // A folder from Folder… still on its way into the draft goes with this message, never with the next.
        guard !sending, !chat.sharingFolders else { return }
        let refineEnabled = VoicePreferences.refineDictation()
        let phase = chatDictationPhase
        let hasPendingAudio = FieldDictation.hasPendingAudio(in: chat)
        guard !chat.draft.isEmpty || hasPendingAudio else { return }
        let action = pendingSend.requestSend(mode, dictationPhase: phase, refinementEnabled: refineEnabled)
        guard action != .ignore else { return }
        sending = true
        let looking = screen.deckLooking
        #if os(macOS)
        // Sent from a card's answer, whose card goes with the send: the keyboard stays in the composer.
        if focusedAnswer != nil { screen.focusComposerRequest += 1 }
        #endif
        Task {
            defer {
                pendingSend.cancel()
                sending = false
            }
            switch action {
            case .ignore:
                return
            case .sendImmediately:
                // What is sent is what the fields show: dictation, into the main one or a card's, stops first, its last
                // words kept.
                guard await FieldDictation.finishForSend(in: chat, timeout: Self.sendRefinementTimeout),
                      !chat.draft.isEmpty else { return }
                await sendDraft(mode, looking: looking)
            case .stopWithRefinementAndWait, .waitForRefinement:
                let completed = await FieldDictation.finishForSend(in: chat, timeout: Self.sendRefinementTimeout)
                guard completed else { return }
                let next = pendingSend.refinementFinished()
                if case .sendNow(let sendMode) = next, !chat.draft.isEmpty {
                    await sendDraft(sendMode, looking: looking)
                }
            case .sendNow(let sendMode):
                if !chat.draft.isEmpty {
                    await sendDraft(sendMode, looking: looking)
                }
            }
        }
    }

    private func sendDraft(_ mode: SendMode, looking: DeckLooking?) async {
        FieldDictation.recordSend(in: chat)
        await chat.send(mode: mode, looking: looking)
    }
}

#if os(iOS)
private extension View {
    /// The camera cover and permission-denied alert for Take Photo in the + menu.
    func composerCamera(shooting: Binding<Bool>, denied: Binding<Bool>, chat: ChatStore) -> some View {
        fullScreenCover(isPresented: shooting) {
            CameraPicker(
                onCapture: { image in
                    UXLog.shared.record(.compose, "attach", ["kind": .word("camera")])
                    _ = ItemImport.attach(photo: image, to: chat)
                    shooting.wrappedValue = false
                },
                onCancel: { shooting.wrappedValue = false }
            )
            .ignoresSafeArea()
        }
        .cameraPermissionAlert(denied: denied)
    }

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

/// A ↩ Reply card: the quoted text (tap: expand or collapse), ×, and its own answer field with its 🎙.
struct QuoteCard: View {
    @Binding var quote: Quote
    let index: Int
    var focused: FocusState<Int?>.Binding
    var sending = false
    /// Return in the answer (a computer's keyboard): sends, as in the main field.
    var onKey: (ComposerKey) -> Void = { _ in }
    var remove: () -> Void
    @State private var expanded = false
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(ChatScreenModel.self) private var screen
    @Environment(InstancesStore.self) private var store: InstancesStore?
    #if os(iOS)
    @State private var answerHeight: CGFloat = 40
    @State private var answerFocused = false
    @State private var focusRequest = 0
    #endif

    private var dictation: FieldDictation { .of(screen.chat, answer: index) }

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
            HStack(alignment: .bottom, spacing: Design.Space.s4) {
                answerField
                DictateButton(dictation, text: $quote.answer, instance: screen.instance)
                    .id(ObjectIdentifier(dictation))
                    .disabled(sending)
            }
            .padding(Design.Space.s4)
            .background(Color.canvas, in: RoundedRectangle(cornerRadius: Design.Radius.card, style: .continuous))
        }
        .padding(Design.Space.s8)
        .elevatedBlock()
        // Another quote in this place (the cards changed some other way): dictation does not follow into its answer.
        .onChange(of: quote.quote) { dictation.stopNow() }
        // 🎙 beside a Reply: this card's answer dictates as soon as the card is drawn.
        .onChange(of: screen.dictateQuoteRequest, initial: true) { _, request in
            guard request == index else { return }
            screen.dictateQuoteRequest = nil
            guard dictation.phase == .idle else { return }
            Task {
                await dictation.start($quote.answer, language: VoicePreferences.language(for: screen.instance),
                                      client: store?.client, instance: screen.instance)
            }
        }
        // Chat → Dictate goes where the keyboard is.
        .onChange(of: screen.dictateRequest) {
            guard focused.wrappedValue == index else { return }
            Task {
                await dictation.toggle($quote.answer, language: VoicePreferences.language(for: screen.instance),
                                       client: store?.client, instance: screen.instance)
            }
        }
    }

    private var answerField: some View {
        Group {
            #if os(iOS)
            ComposerTextView(text: $quote.answer, height: $answerHeight, focused: $answerFocused,
                             placeholder: String(localized: "Your answer to this"), maxHeight: 140,
                             focusRequest: focusRequest, onKey: onKey,
                             onPaste: { providers in
                                 UXLog.shared.record(.compose, "attach", ["kind": .word("paste")])
                                 Task { _ = await ItemImport.attach(providers, to: screen.chat) }
                             })
                .frame(height: answerHeight)
                .composerFieldEdges()
                .padding(.vertical, Design.Composer.clipInset)
                .onChange(of: focused.wrappedValue, initial: true) { _, value in
                    if value == index { focusRequest += 1 }
                }
                .onChange(of: answerFocused) { _, value in
                    if value {
                        UXLog.shared.record(.compose, "focus")
                        focused.wrappedValue = index
                    }
                    else if focused.wrappedValue == index { focused.wrappedValue = nil }
                }
                .accessibilityLabel("Answer to quote \(index + 1)")
            #else
            TextField("Your answer to this", text: $quote.answer, axis: .vertical)
                .lineLimit(1...6)
                .focused(focused, equals: index)
                .onChange(of: focused.wrappedValue) { _, value in
                    if value == index { UXLog.shared.record(.compose, "focus") }
                }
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
                .frame(minHeight: DictateButton.compactSide)     // one line centred on 🎙
                .accessibilityLabel("Answer to quote \(index + 1)")
            #endif
        }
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
