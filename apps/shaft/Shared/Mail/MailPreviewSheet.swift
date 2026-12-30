import SHAFTKit
import SwiftUI
#if os(macOS)
import AppKit
#else
import UIKit
#endif

struct MailPreviewSheet: View {
    let request: MailPreviewRequest

    @Environment(\.dismiss) private var dismiss
    @Environment(InstancesStore.self) private var store: InstancesStore?
    @State private var preview: MailPreview?
    @State private var failure: APIError?
    @State private var expanded: Set<String> = []
    @State private var images: Set<String> = []
    @State private var pendingLink: URL?

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            ViewThatFits(in: .horizontal) {
                HStack(spacing: Design.Space.s12) {
                    subject.fixedSize(horizontal: true, vertical: false)
                    Spacer()
                    actions
                }
                VStack(alignment: .leading, spacing: Design.Space.s8) {
                    subject
                    actions
                }
            }
            .padding(Design.Space.s16)
            Divider()
            content
        }
        #if os(macOS)
        .frame(minWidth: 520, idealWidth: 740, minHeight: 420, idealHeight: 640)
        #endif
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(Color.canvas)
        .environment(\.openURL, OpenURLAction { _ in .discarded })
        .task { await load() }
        .onChange(of: store?.client.credential) { dismiss() }
        .alert(linkTitle, isPresented: Binding(get: { pendingLink != nil }, set: { if !$0 { pendingLink = nil } }),
               presenting: pendingLink) { url in
            Button { openOutside(url) } label: { Text("Open", tableName: "MailPreview") }
            Button { copy(url) } label: { Text("Copy Link", tableName: "MailPreview") }
            Button(role: .cancel) {} label: { Text("Cancel", tableName: "MailPreview") }
        } message: { url in
            Text(verbatim: url.absoluteString)
        }
    }

    @ViewBuilder
    private var subject: some View {
        if let preview, !preview.subject.isEmpty {
            Text(verbatim: preview.subject).font(.title2).bold().accessibilityAddTraits(.isHeader)
        } else {
            Text("Email", tableName: "MailPreview").font(.title2).bold().accessibilityAddTraits(.isHeader)
        }
    }

    private var actions: some View {
        HStack {
            Button {
                let canonical = preview?.url
                openOutside(canonical.flatMap { MailLinks.isEmail($0) ? $0 : nil } ?? request.url)
            } label: {
                Label { Text("Open in Gmail", tableName: "MailPreview") } icon: {
                    Image(systemName: "arrow.up.right")
                }
            }
            Button { dismiss() } label: { Text("Done", tableName: "MailPreview") }
                .keyboardShortcut(.cancelAction)
        }
        .buttonStyle(.bordered)
    }

    @ViewBuilder
    private var content: some View {
        if let preview {
            ScrollView {
                VStack(alignment: .leading, spacing: Design.Space.s12) {
                    if preview.omitted > 0 {
                        Text("\(preview.omitted) older messages aren’t shown.", tableName: "MailPreview")
                            .font(.footnote).foregroundStyle(Color.textSecondary)
                    }
                    ForEach(preview.messages.sorted { $0.date < $1.date }) { message in
                        messageRow(message)
                    }
                }
                .padding(Design.Space.s16)
            }
        } else if let failure {
            Group {
                switch failure.code {
                case "not_found":
                    Text("This email is no longer available.", tableName: "MailPreview")
                case "refused":
                    Text("The instance can’t read this email.", tableName: "MailPreview")
                default:
                    Text("Couldn’t load this email.", tableName: "MailPreview")
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .padding()
        } else {
            ProgressView { Text("Loading email…", tableName: "MailPreview") }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
    }

    private func messageRow(_ message: MailPreviewMessage) -> some View {
        DisclosureGroup(isExpanded: Binding(get: { expanded.contains(message.id) }, set: { value in
            if value { expanded.insert(message.id) } else { expanded.remove(message.id) }
        })) {
            if expanded.contains(message.id) { messageBody(message) }
        } label: {
            VStack(alignment: .leading, spacing: Design.Space.s4) {
                HStack(alignment: .firstTextBaseline) {
                    Text(verbatim: message.from.name.isEmpty ? message.from.address : message.from.name)
                        .font(.headline)
                        .lineLimit(1)
                    Spacer(minLength: Design.Space.s8)
                    Text(message.date, format: .dateTime.day().month().year().hour().minute())
                        .font(.caption)
                        .foregroundStyle(Color.textSecondary)
                        .lineLimit(1)
                }
                if !expanded.contains(message.id), !message.snippet.isEmpty {
                    Text(verbatim: message.snippet)
                        .font(.subheadline)
                        .foregroundStyle(Color.textSecondary)
                        .lineLimit(1)
                }
            }
        }
        .padding(Design.Space.s12)
        .background(Color.elevated, in: .rect(cornerRadius: Design.Radius.card))
    }

    private func messageBody(_ message: MailPreviewMessage) -> some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            Text(verbatim: message.from.address)
            if !message.to.isEmpty { Text("To: \(message.to)", tableName: "MailPreview") }
            if !message.cc.isEmpty { Text("Cc: \(message.cc)", tableName: "MailPreview") }
            if message.remoteImages, !images.contains(message.id) {
                Button {
                    images.insert(message.id)
                } label: {
                    Text("Show images", tableName: "MailPreview")
                }
                Text("The sender may learn that you opened this email.", tableName: "MailPreview")
            }
            if let html = message.html {
                MailMessageHTML(html: html, styled: message.styled, showImages: images.contains(message.id),
                                onLink: confirm)
            } else if let text = message.text {
                Text(MailExternalLink.attributed(text))
                    .font(.body)
                    .foregroundStyle(Color.textPrimary)
                    .textSelection(.enabled)
                    .environment(\.openURL, OpenURLAction { url in
                        confirm(url)
                        return .handled
                    })
            }
            if message.cut {
                Text("This message was shortened.", tableName: "MailPreview")
            }
            ForEach(Array(message.attachments.enumerated()), id: \.offset) { _, attachment in
                Label {
                    HStack {
                        Text(verbatim: attachment.name)
                        Text(Int64(attachment.size), format: .byteCount(style: .file))
                            .foregroundStyle(Color.textSecondary)
                    }
                } icon: {
                    Image(systemName: "paperclip")
                }
            }
        }
        .font(.footnote)
        .foregroundStyle(Color.textSecondary)
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.top, Design.Space.s8)
    }

    private var linkTitle: String {
        if let host = pendingLink?.host(), !host.isEmpty {
            return String(localized: "Open \(host)?", table: "MailPreview")
        }
        return String(localized: "Open this link?", table: "MailPreview")
    }

    private func confirm(_ url: URL) {
        if MailExternalLink.allows(url) { pendingLink = url }
    }

    private func load() async {
        do {
            let mail = try await request.client.mailPreview(request.instance, url: request.url)
            try Task.checkCancellation()
            expanded = [mail.target]
            preview = mail
        } catch {
            guard !Task.isCancelled, let error = APIError.from(error) else { return }
            if error.lacksMailPreview {
                dismiss()
                request.openGmail(request.url)
            } else {
                failure = error
            }
        }
    }

    private func openOutside(_ url: URL) {
        guard MailExternalLink.allows(url) else { return }
        #if os(macOS)
        NSWorkspace.shared.open(url)
        #else
        Task { await UIApplication.shared.open(url) }
        #endif
    }

    private func copy(_ url: URL) {
        #if os(macOS)
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(url.absoluteString, forType: .string)
        #else
        UIPasteboard.general.string = url.absoluteString
        #endif
    }
}

enum MailExternalLink {
    /// Not an address that reads as another one: a user name before the host, or a line break in a mailto.
    static func allows(_ url: URL) -> Bool {
        switch url.scheme?.lowercased() {
        case "http", "https": url.host()?.isEmpty == false && url.user() == nil && url.password() == nil
        case "mailto", "tel": url.absoluteString.range(of: "%0[ad]", options: [.regularExpression, .caseInsensitive]) == nil
        default: false
        }
    }

    static func attributed(_ text: String) -> AttributedString {
        var attributed = TextLinks.attributed(text, allowed: allows)
        for match in text.matches(of: /(?i)(?:^|[^\w\/@])((?:mailto|tel):[^\s<>"']+)/) {
            let raw = match.1
            let address = raw.trimmingCharacters(in: CharacterSet(charactersIn: ".,;!?)]"))
            let end = text.index(raw.startIndex, offsetBy: address.count)
            guard let url = URL(string: address), allows(url),
                  let range = Range(raw.startIndex..<end, in: attributed),
                  attributed[range].runs.allSatisfy({ $0.link == nil }) else { continue }
            attributed[range].link = url
        }
        return attributed
    }
}
