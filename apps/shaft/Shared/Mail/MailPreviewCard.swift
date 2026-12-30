import SHAFTKit
import SwiftUI

struct MailPreviewCard: View {
    let box: MailLinks.Box
    let instance: String
    let client: APIClient

    @Environment(FilePreview.self) private var preview: FilePreview?
    @Environment(\.openURL) private var openURL
    @State private var state: LoadState = .loading
    /// The access what is shown was read under.
    @State private var loaded: [Int] = []

    private enum LoadState {
        case loading
        case ready(MailPreview, MailPreviewMessage)
        case failed(APIError?)
        case olderServer
    }

    var body: some View {
        Group {
            switch state {
            case .loading:
                placeholder { ProgressView { Text("Loading email…", tableName: "MailPreview") } }
            case .ready(let mail, let message):
                Button {
                    if !ChatLink.follow(box.url, instance: instance, client: client, preview: preview, open: nil) {
                        openURL(box.url)
                    }
                } label: {
                    card(subject: mail.subject, sender: message.from.name.isEmpty ? message.from.address : message.from.name,
                         date: message.date, snippet: message.snippet, attachments: message.attachments.count)
                }
                .buttonStyle(.plain)
                .accessibilityHint(Text("Opens the email preview", tableName: "MailPreview"))
                .overlay(alignment: .bottomTrailing) { gmail }
            case .failed(let failure):
                placeholder {
                    VStack(alignment: .leading, spacing: Design.Space.s4) {
                        title.font(.headline).lineLimit(1)
                        MailPreviewFailure(error: failure)
                            .font(.subheadline)
                            .foregroundStyle(Color.textSecondary)
                            .lineLimit(2)
                    }
                    .padding(Design.Space.s12)
                    .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
                }
                .overlay(alignment: .bottomTrailing) { gmail }
            case .olderServer:
                Link(destination: box.url) { Text(verbatim: box.label) }
            }
        }
        .environment(\.openURL, OpenURLAction { _ in .systemAction })
        .task(id: MailPreviewCache.shared.generation(instance)) {
            if loaded != MailPreviewCache.shared.generation(instance) { state = .loading }
            await load()
        }
    }

    /// What the reply called the email; a bare address says nothing to a reader.
    private var title: Text {
        URL(string: box.label)?.scheme == nil ? Text(verbatim: box.label) : Text("Email", tableName: "MailPreview")
    }

    /// Over the card's last row, which keeps its place for it: the message itself is always one tap away.
    private var gmail: some View {
        Link(destination: box.url) {
            Label { Text(verbatim: "Gmail") } icon: { Image(systemName: "arrow.up.right") }
                .font(.caption.weight(.medium))
                .foregroundStyle(Color.brand)
                .padding(Design.Space.s12)
                .contentShape(.rect)
        }
        .buttonStyle(.plain)
        .accessibilityLabel(Text("Open in Gmail", tableName: "MailPreview"))
    }

    /// As tall as the card it stands for: the feed must not move when the email arrives, or does not.
    private func placeholder(@ViewBuilder _ content: () -> some View) -> some View {
        card(subject: " ", sender: " ", date: nil, snippet: " ", attachments: 0)
            .hidden()
            .overlay { content() }
            .overlay { RoundedRectangle(cornerRadius: Design.Radius.card).strokeBorder(Color.hairline) }
    }

    private func card(subject: String, sender: String, date: Date?, snippet: String, attachments: Int) -> some View {
        VStack(alignment: .leading, spacing: Design.Space.s4) {
            HStack {
                Label {
                    Text(verbatim: sender.isEmpty ? " " : sender).lineLimit(1)
                } icon: {
                    Image(systemName: "envelope")
                }
                Spacer(minLength: Design.Space.s8)
                if let date { Text(date, format: .dateTime.day().month().year()).lineLimit(1) }
            }
            .font(.subheadline)
            .foregroundStyle(Color.textSecondary)
            Text(verbatim: subject.isEmpty ? " " : subject)
                .font(.headline)
                .lineLimit(1)
            Text(verbatim: snippet)
                .font(.subheadline)
                .foregroundStyle(Color.textSecondary)
                .lineLimit(2, reservesSpace: true)
            Label {
                Text("\(attachments) attachments", tableName: "MailPreview")
            } icon: {
                Image(systemName: "paperclip")
            }
            .font(.caption)
            .foregroundStyle(Color.textSecondary)
            .opacity(attachments > 0 ? 1 : 0)
            .accessibilityHidden(attachments == 0)
        }
        .padding(Design.Space.s12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color.elevated, in: .rect(cornerRadius: Design.Radius.card))
        .overlay {
            RoundedRectangle(cornerRadius: Design.Radius.card).strokeBorder(Color.hairline)
        }
        .contentShape(.rect(cornerRadius: Design.Radius.card))
        .accessibilityElement(children: .combine)
    }

    private func load() async {
        if case .ready = state {} else { state = .loading }
        loaded = MailPreviewCache.shared.generation(instance)
        do {
            let mail = try await MailPreviewCache.shared.brief(instance, url: box.url, client: client)
            guard !Task.isCancelled else { return }
            if let message = mail.messages.first(where: { $0.id == mail.target }) {
                state = .ready(mail, message)
            } else {
                state = .failed(nil)
            }
        } catch {
            guard !Task.isCancelled, let failure = APIError.from(error) else { return }
            state = failure.lacksMailPreview ? .olderServer : .failed(failure)
        }
    }
}

/// Why an email cannot be shown, in the box and in the sheet.
struct MailPreviewFailure: View {
    let error: APIError?

    var body: some View {
        switch error?.code {
        case "not_found":
            Text("This email is no longer available.", tableName: "MailPreview")
        case "refused":
            Text("The instance can’t read this email.", tableName: "MailPreview")
        default:
            Text("Couldn’t load this email.", tableName: "MailPreview")
        }
    }
}

struct MailReplyContent<Content: View>: View {
    let display: (text: String, boxes: [MailLinks.Box])
    let instance: String
    let client: APIClient
    @ViewBuilder var content: () -> Content

    var body: some View {
        if display.boxes.isEmpty {
            content()
        } else {
            VStack(alignment: .leading, spacing: Design.Space.s8) {
                if !display.text.isEmpty { content() }
                ForEach(Array(display.boxes.enumerated()), id: \.offset) { _, box in
                    MailPreviewCard(box: box, instance: instance, client: client)
                        .id(box.url)
                }
            }
        }
    }
}
