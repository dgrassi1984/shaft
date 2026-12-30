import SHAFTKit
import SwiftUI

@MainActor
@Observable
final class AttachmentZipper {
    struct Job {
        let message: String
        var done: Int
        let total: Int
        fileprivate let token = UUID()
    }

    typealias MakeArchive = @Sendable ([Attachment], String, APIClient, @escaping @Sendable (Int) -> Void) async throws
        -> AttachmentArchive.Archive

    let saver = DocumentSaver()
    private(set) var job: Job?
    @ObservationIgnored private var task: Task<Void, Never>?
    @ObservationIgnored private var waiting: (() -> Void)?
    @ObservationIgnored var hidden = false {
        didSet {
            guard !hidden, let outcome = waiting else { return }
            waiting = nil
            outcome()
        }
    }
    private let make: MakeArchive

    init(make: @escaping MakeArchive = AttachmentArchive.make) {
        self.make = make
    }

    @discardableResult
    func start(message: String, attachments: [Attachment], title: String, client: APIClient) -> Task<Void, Never>? {
        guard job == nil, waiting == nil else { return nil }
        let job = Job(message: message, done: 0, total: attachments.count)
        self.job = job
        let token = job.token
        let task = Task { [weak self, make] in
            defer {
                if let self, self.job?.token == token {
                    self.job = nil
                    self.task = nil
                }
            }
            do {
                let archive = try await make(attachments, title, client) { [weak self] done in
                    Task { @MainActor [weak self] in
                        guard let self, let job = self.job, job.token == token, done > job.done else { return }
                        self.job?.done = done
                    }
                }
                guard let self, self.job?.token == token else { return }
                let warning = archive.missing.isEmpty ? nil : String(
                    localized: "The zip contains the other files. These could not be downloaded:\n\(AttachmentArchive.details(archive.missing))",
                    table: "Attachments"
                )
                deliver { [saver] in saver.save(archive.data, name: archive.name, warning: warning) }
            } catch {
                guard let self, self.job?.token == token, let failure = APIError.from(error) else { return }
                deliver { [saver] in
                    saver.problem = String(localized: "Could not download the attachments: \(failure.message)", table: "Attachments")
                }
            }
        }
        self.task = task
        return task
    }

    func cancel() {
        job = nil
        task?.cancel()
        task = nil
        waiting = nil
    }

    private func deliver(_ outcome: @escaping () -> Void) {
        // A hidden tab's save panel or alert would open over the tab on screen.
        if hidden { waiting = outcome } else { outcome() }
    }
}

extension View {
    func attachmentZips(_ zipper: AttachmentZipper) -> some View {
        modifier(AttachmentZipPresentation(zipper: zipper))
    }
}

private struct AttachmentZipPresentation: ViewModifier {
    let zipper: AttachmentZipper
    @Environment(\.pageChrome) private var pageChrome

    func body(content: Content) -> some View {
        content
            .documentExport(zipper.saver)
            .onChange(of: pageChrome, initial: true) { zipper.hidden = pageChrome == .hidden }
            .onDisappear { zipper.cancel() }
    }
}
