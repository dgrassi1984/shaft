import SHAFTKit
import SwiftUI

struct FileRequestCard: View {
    let request: FileRequest
    let file: String?
    let attachments: [Attachment]
    let fallbackText: String
    let open: Bool
    @Environment(ChatScreenModel.self) private var screen
    #if os(iOS)
    @Environment(InstancesStore.self) private var store
    @Environment(FilePreview.self) private var preview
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

    static func copyText(_ request: FileRequest, fallback: String) -> String {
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
            if isMarks {
                marksHeader
            } else {
                unknownKindBody
            }
            if let said = request.said ?? pending?.said ?? answeredElsewhere {
                Text(verbatim: said)
                    .font(.callout).foregroundStyle(Color.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
            } else if open, !screen.archived, request.state == "pending", pending?.answer == nil,
                      isMarks, let file {
                actions(file: file)
            } else if isMarks {
                Text("No longer waiting for an answer.", tableName: "PDFMarks")
                    .font(.callout).foregroundStyle(Color.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    @ViewBuilder
    private var marksHeader: some View {
        let title = Self.headingText(request)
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
        if let pages = request.pages, !pages.isEmpty {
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
