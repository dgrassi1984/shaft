import PhotosUI
import SHAFTKit
import SwiftUI
#if os(iOS)
import UIKit
#endif

struct FileRequestCard: View {
    let request: FileRequest
    let file: String?
    let attachments: [Attachment]
    let fallbackText: String
    let open: Bool
    @Environment(ChatScreenModel.self) private var screen
    @State private var choosingPhoto = false
    @State private var pickedPhoto: PhotosPickerItem?
    @State private var loadingPhoto = false
    #if os(iOS)
    @Environment(InstancesStore.self) private var store
    @Environment(FilePreview.self) private var preview
    @State private var takingPhoto = false
    @State private var cameraDenied = false
    #endif

    private var pending: QuestionAnswers.Pending? {
        file.flatMap { screen.chat.questionAnswers.pending[$0] }
    }

    /// What the server says to a second press, until the feed brings how the first one ended.
    private var answeredElsewhere: String? {
        pending?.answer != nil || pending?.error?.code == "closed" ? pending?.error?.message : nil
    }

    private var targetAttachment: Attachment? {
        let index = request.urlIndex ?? 0
        return attachments.indices.contains(index) ? attachments[index] : nil
    }

    private var isMarks: Bool { request.kind == "marks" }
    private var isPhoto: Bool { request.kind == "photo" }

    private var photoSend: OutboxEntry? {
        file.flatMap { screen.chat.photoAnswer(to: $0) }
    }

    static func copyText(_ request: FileRequest, fallback: String) -> String {
        if request.kind == "photo" {
            return [request.purpose ?? fallback, request.note].filter { !$0.isEmpty }.joined(separator: "\n")
        }
        guard request.kind == "marks" else {
            if !fallback.isEmpty { return fallback }
            return [request.name, request.note, request.kind].filter { !$0.isEmpty }.joined(separator: "\n")
        }
        return [headingText(request), request.note].filter { !$0.isEmpty }.joined(separator: "\n")
    }

    private static func headingText(_ request: FileRequest) -> String {
        let name = request.name
        switch request.purpose {
        case "signature":
            return name.isEmpty
                ? String(localized: "Sign document", table: "PDFMarks")
                : String(localized: "Sign \(name)", table: "PDFMarks")
        case "notes":
            return name.isEmpty
                ? String(localized: "Write notes", table: "PDFMarks")
                : String(localized: "Write notes on \(name)", table: "PDFMarks")
        default:
            if let purpose = request.purpose, !purpose.isEmpty {
                return name.isEmpty ? purpose : "\(purpose): \(name)"
            }
            return name
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            if isMarks || isPhoto {
                requestHeader
            } else {
                unknownKindBody
            }
            if let said = request.said ?? pending?.said ?? answeredElsewhere, !isPhoto || !said.isEmpty {
                Text(verbatim: said)
                    .font(.callout).foregroundStyle(Color.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
            } else if open, request.state == "pending", pending?.answer == nil,
                      (isMarks || isPhoto), let file {
                if isPhoto { photoActions(file: file) }
                else { actions(file: file) }
            } else if isMarks || isPhoto {
                Text("No longer waiting for an answer.", tableName: "PDFMarks")
                    .font(.callout).foregroundStyle(Color.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .photosPicker(isPresented: $choosingPhoto, selection: $pickedPhoto, matching: .images)
        .onChange(of: pickedPhoto) { _, item in
            guard let item, let file else { return }
            loadingPhoto = true
            pickedPhoto = nil
            Task {
                defer { loadingPhoto = false }
                if let (bytes, name) = await ItemImport.photo(item) {
                    await screen.chat.sendRequestedPhoto(bytes, name: name, mimeType: ItemImport.photoMIMEType(name),
                                                         to: file)
                } else {
                    screen.chat.attachFailed(String(localized: "Could not read the photo.", table: "PhotoRequest"))
                }
            }
        }
        #if os(iOS)
        .fullScreenCover(isPresented: $takingPhoto) {
            if let file {
                RequestedPhotoCamera(instruction: request.purpose ?? fallbackText, close: { takingPhoto = false }) {
                    bytes, name in
                    await screen.chat.sendRequestedPhoto(bytes, name: name, mimeType: "image/jpeg", to: file)
                }
            }
        }
        .cameraPermissionAlert(denied: $cameraDenied)
        #endif
    }

    @ViewBuilder
    private var requestHeader: some View {
        let title = isPhoto ? request.purpose ?? fallbackText : Self.headingText(request)
        if !title.isEmpty {
            Text(verbatim: title)
                .font(.headline).foregroundStyle(Color.textPrimary)
                .fixedSize(horizontal: false, vertical: true)
        }
        if !request.note.isEmpty {
            Text(verbatim: request.note)
                .font(.callout).foregroundStyle(Color.textSecondary)
                .fixedSize(horizontal: false, vertical: true)
        }
        if isMarks, let pages = request.pages, !pages.isEmpty {
            let list = pages.map(String.init).joined(separator: ", ")
            Group {
                if pages.count == 1 {
                    Text("Page \(list)", tableName: "PDFMarks")
                } else {
                    Text("Pages \(list)", tableName: "PDFMarks")
                }
            }
            .font(Design.Text.metadata).foregroundStyle(Color.textSecondary)
        }
    }

    /// Plain text fallback for an unknown request kind, so newer servers never crash this build.
    @ViewBuilder
    private var unknownKindBody: some View {
        let text = Self.copyText(request, fallback: fallbackText)
        if !text.isEmpty {
            Text(verbatim: text)
                .font(.body).foregroundStyle(Color.textPrimary)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    @ViewBuilder
    private func actions(file: String) -> some View {
        if let pending, pending.sending {
            Label {
                Text("Answering…", tableName: "PDFMarks")
            } icon: {
                Image(systemName: "arrow.up.circle").accessibilityHidden(true)
            }
            .font(Design.Text.metadata).foregroundStyle(Color.textSecondary)
            .accessibilityIdentifier("answer-sending-\(pending.request.mid)")
        } else {
            if let error = pending?.error {
                Text(error.message).font(.callout).foregroundStyle(Color.textSecondary)
            }
            #if os(iOS)
            FlowLayout(spacing: Design.Space.s12) {
                Button { openToMark(file: file) } label: {
                    Text("Write on it", tableName: "PDFMarks")
                }
                .buttonStyle(CompactAccentButton())
                .disabled(targetAttachment == nil)
                .accessibilityHint(Text("Opens this PDF to write on it", tableName: "PDFMarks"))
                notNowButton(file: file)
            }
            #else
            Text("Open this card on iPhone or iPad to write on it", tableName: "PDFMarks")
                .font(.callout).foregroundStyle(Color.textSecondary)
                .fixedSize(horizontal: false, vertical: true)
            notNowButton(file: file)
            #endif
        }
    }

    @ViewBuilder
    private func photoActions(file: String) -> some View {
        if let photoSend {
            Group {
                if photoSend.state == .sending {
                    Text("Sending photo…", tableName: "PhotoRequest")
                } else {
                    Text("Photo not sent.", tableName: "PhotoRequest")
                    if let reason = photoSend.reason { Text(verbatim: reason) }
                }
            }
            .font(.callout).foregroundStyle(Color.textSecondary)
            if photoSend.state == .notSent, !screen.chat.unsent.contains(where: { $0.mid == photoSend.mid }) {
                // An ended chat does not show the message that was not sent, with its own buttons.
                FlowLayout(spacing: Design.Space.s12) {
                    Button("Retry") { Task { await screen.chat.retry(photoSend.mid) } }
                        .buttonStyle(CompactAccentButton())
                    Button("Discard") { screen.chat.discardUnsent(photoSend.mid) }
                        .buttonStyle(.plain)
                }
            }
        } else if pending?.sending == true {
            Text("Answering…", tableName: "PDFMarks")
                .font(.callout).foregroundStyle(Color.textSecondary)
        } else {
            if let error = pending?.error {
                Text(error.message).font(.callout).foregroundStyle(Color.textSecondary)
            }
            FlowLayout(spacing: Design.Space.s12) {
                #if os(iOS)
                Button {
                    PhotoCodes.warmUp()
                    Task {
                        if await CameraAccess.request() {
                            if screen.chat.canAnswerPhotoRequest(file) { takingPhoto = true }
                        } else { cameraDenied = true }
                    }
                } label: {
                    Text("Take photo", tableName: "PhotoRequest")
                }
                .buttonStyle(CompactAccentButton())
                .disabled(!CameraAccess.isAvailable)
                #endif
                Button {
                    PhotoCodes.warmUp()
                    choosingPhoto = true
                } label: {
                    Text("Choose a photo", tableName: "PhotoRequest")
                }
                .buttonStyle(CompactAccentButton())
                notNowButton(file: file)
            }
            .disabled(loadingPhoto || !screen.chat.canAnswerPhotoRequest(file))
        }
    }

    private func notNowButton(file: String) -> some View {
        Button { decline(file: file) } label: {
            Text("Not now", tableName: "PDFMarks")
                .font(Design.Text.pill).foregroundStyle(Color.textSecondary)
                .quietHitArea()
        }
        .buttonStyle(.plain)
        .disabled(!screen.chat.confirmed || screen.chat.chatID == nil)
        .accessibilityHint(Text("Declines this request for now", tableName: "PDFMarks"))
    }

    #if os(iOS)
    private func openToMark(file: String) {
        guard let attachment = targetAttachment else { return }
        let markRequest = PDFMarkRequest(card: file, purpose: request.purpose, pages: request.pages ?? [])
        preview.open(attachment, client: store.client, request: markRequest)
    }
    #endif

    private func decline(file: String) {
        Task {
            if pending?.request.picked == [1] {
                await screen.chat.retryQuestion(file: file)
            } else {
                await screen.chat.answerQuestion(file: file, picked: [1], other: nil, isDraft: true)
            }
        }
    }
}

#if os(iOS)
private struct RequestedPhotoCamera: View {
    let instruction: String
    let close: @MainActor () -> Void
    let send: @MainActor (Data, String) async -> Void
    @State private var image: UIImage?
    @State private var sending = false
    @State private var failed = false

    var body: some View {
        Group {
            if let image {
                VStack {
                    HStack {
                        Spacer()
                        Button("Close") { close() }
                    }
                    Image(uiImage: image)
                        .resizable()
                        .scaledToFit()
                        .frame(maxHeight: .infinity)
                        .accessibilityLabel(Text("Captured photo", tableName: "PhotoRequest"))
                    HStack {
                        Button { self.image = nil } label: { Text("Retake", tableName: "PhotoRequest") }
                        Spacer()
                        Button {
                            guard let (data, name) = ItemImport.cameraPhoto(image) else {
                                failed = true
                                return
                            }
                            sending = true
                            close()
                            Task { await send(data, name) }
                        } label: { Text("Send", tableName: "PDFMarks") }
                    }
                }
                .padding()
                .disabled(sending)
            } else {
                VoiceCameraView(instruction: instruction, onShutter: {}, onCapture: { shot, _ in image = shot },
                                onFailure: {}, onClose: { close() })
            }
        }
        .alert(String(localized: "Could not read the photo.", table: "PhotoRequest"), isPresented: $failed) {
            Button("OK", role: .cancel) {}
        }
    }
}
#endif
