import SHAFTKit
import SwiftUI
import UniformTypeIdentifiers

/// A message's files: pictures as thumbnails (space kept while they load), the rest as chips. Word files open as
/// artifacts in a chat; other files open as Markdown pages or in the file preview.
struct AttachmentsView: View {
    let attachments: [Attachment]
    let instance: String
    let ts: Date?
    let message: String
    @Environment(InstancesStore.self) private var store
    @Environment(FilePreview.self) private var preview
    @Environment(ChatScreenModel.self) private var screen: ChatScreenModel?

    var body: some View {
        if !attachments.isEmpty {
            VStack(alignment: .leading, spacing: Design.Space.s8) {
                ForEach(Array(attachments.enumerated()), id: \.offset) { _, attachment in
                    let open = {
                        if let screen, (attachment.name as NSString).pathExtension.lowercased() == "docx" {
                            preview.openWord(attachment, instance: screen.instance, client: store.client) { screen.openArtifact($0) }
                        } else {
                            preview.open(attachment, client: store.client)
                        }
                    }
                    if attachment.image {
                        Button(action: open) {
                            Thumbnail(attachment: attachment)
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel("Picture \(attachment.name)")
                        .accessibilityHint("Opens it")
                        .attachmentDrag(attachment, client: store.client, preview: preview, open: open)
                    } else {
                        Button(action: open) {
                            FileChip(name: attachment.name, bytes: attachment.bytes,
                                     busy: preview.loading == attachment.name)
                        }
                        .buttonStyle(.plain)
                        .accessibilityHint("Opens it")
                        .attachmentDrag(attachment, client: store.client, preview: preview, open: open)
                    }
                }
                if attachments.count > 1 { downloadAll }
            }
        }
    }

    private var downloadAll: some View {
        let zipper = preview.zipper
        let job = zipper.job.flatMap { $0.message == message ? $0 : nil }
        let actionLabel = job == nil
            ? String(localized: "Download all \(attachments.count) attachments as a zip", table: "Attachments")
            : String(localized: "Cancel attachment download", table: "Attachments")
        return Button {
            if zipper.job?.message == message {
                zipper.cancel()
            } else {
                let title = AttachmentArchive.title(instance: instance, at: ts ?? .now, timeZone: .current)
                zipper.start(message: message, attachments: attachments, title: title, client: store.client)
            }
        } label: {
            HStack(spacing: Design.Space.s8) {
                if let job {
                    ProgressView().controlSize(.small)
                    if job.done < job.total {
                        Text("Downloading \(job.done + 1) of \(job.total)…", tableName: "Attachments")
                    } else {
                        Text("Making the zip…", tableName: "Attachments")
                    }
                } else {
                    Image(systemName: "arrow.down.circle")
                    Text("Download All", tableName: "Attachments")
                }
            }
            .font(Design.Text.pill)
            .foregroundStyle(Color.brand)
            .lineLimit(1)
            #if os(iOS)
            .frame(minHeight: 44)
            #endif
            .quietHitArea()
        }
        .buttonStyle(.plain)
        .disabled(zipper.job != nil && job == nil)
        .accessibilityLabel(Text(verbatim: actionLabel))
        #if os(macOS)
        .help(Text(verbatim: actionLabel))
        #endif
    }
}

struct Thumbnail: View {
    let attachment: Attachment
    @Environment(InstancesStore.self) private var store
    @Environment(\.displayScale) private var scale
    @State private var image: CGImage?
    @State private var failed: String?
    @State private var thumbnailURL: String?
    static let side: CGFloat = 220

    private var shape: RoundedRectangle { RoundedRectangle(cornerRadius: Design.Radius.card, style: .continuous) }

    var body: some View {
        Group {
            if thumbnailURL == attachment.url, let image {
                let size = AttachmentLoader.thumbnailSize(width: image.width, height: image.height, side: Self.side)
                Image(decorative: image, scale: scale)
                    .resizable()
                    .scaledToFit()
                    .frame(width: size.width, height: size.height)
                    .clipShape(shape)
                    .overlay { shape.strokeBorder(Color.hairline) }
                    .contentShape(shape)        // a sliver's margins, or a clear pixel, open it too
            } else if thumbnailURL == attachment.url, let failed {
                FileChip(name: attachment.name, bytes: attachment.bytes, busy: false, note: failed)
            } else {
                shape.fill(Color.elevated)
                    .frame(width: Self.side, height: Self.side * 0.62)
                    .overlay { ProgressView() }
            }
        }
        .task(id: attachment.url) {
            guard !Task.isCancelled else { return }
            let url = attachment.url
            if thumbnailURL != url {
                image = nil
                failed = nil
                thumbnailURL = url
            }
            do {
                let thumbnail = try await AttachmentLoader.shared.thumbnail(url, client: store.client, side: Self.side,
                                                                             scale: scale)
                guard !Task.isCancelled, thumbnailURL == url else { return }
                image = thumbnail
                failed = nil
            } catch {
                guard !Task.isCancelled, thumbnailURL == url else { return }
                if let error = APIError.from(error) { failed = error.message }
            }
        }
    }
}

/// A file as a chip: an icon by its kind, its name and size.
struct FileChip: View {
    let name: String
    let bytes: Int
    var busy = false
    var note: String?

    var body: some View {
        HStack(spacing: Design.Space.s8) {
            if busy {
                ProgressView().controlSize(.small)
            } else {
                Image(systemName: FileChip.symbol(for: name)).foregroundStyle(Color.brand).accessibilityHidden(true)
            }
            VStack(alignment: .leading, spacing: Design.Space.s4) {
                Text(name)
                    .font(.subheadline)
                    .foregroundStyle(Color.textPrimary)
                    .lineLimit(1)
                    .truncationMode(.middle)
                Text(note ?? DocsTree.size(bytes))
                    .font(Design.Text.metadata)
                    .foregroundStyle(Color.textSecondary)
                    .lineLimit(2)
            }
        }
        .padding(.horizontal, Design.Space.s12)
        .padding(.vertical, Design.Space.s8)
        .frame(minHeight: 44)
        .elevatedBlock()
        .accessibilityElement(children: .combine)
    }

    static func symbol(for name: String) -> String {
        let type = UTType(filenameExtension: (name as NSString).pathExtension)
        if type?.conforms(to: .image) == true { return "photo" }
        if type?.conforms(to: .pdf) == true { return "doc.richtext" }
        if type?.conforms(to: .text) == true || type?.conforms(to: .sourceCode) == true { return "doc.text" }
        if type?.conforms(to: .archive) == true { return "doc.zipper" }
        return "doc"
    }
}

private extension View {
    @ViewBuilder
    func attachmentDrag(_ attachment: Attachment, client: APIClient, preview: FilePreview,
                        open: @escaping () -> Void) -> some View {
        #if os(macOS)
        modifier(FileDragOverlay(attachment: attachment, client: client, preview: preview,
                                 thumbnailSide: Thumbnail.side, open: open))
        #else
        self
        #endif
    }
}
