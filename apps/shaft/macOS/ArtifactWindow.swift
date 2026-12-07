import AppKit
import SHAFTKit
import SwiftUI

/// Which artifact a window shows. Opening the same artifact again brings its window forward.
struct ArtifactWindowRef: Codable, Hashable {
    static let windowID = "artifact"
    let instance: String
    let slug: String
}

/// A resizable window for an artifact from the inspector. It can enter and leave full screen, saves the page it shows
/// (Download: one self-contained HTML file) and follows the instance's changes every 3 s.
struct ArtifactWindow: View {
    let ref: ArtifactWindowRef
    @State private var artifacts: ArtifactsStore
    @State private var saver = DocumentSaver()

    init(client: APIClient, ref: ArtifactWindowRef) {
        self.ref = ref
        _artifacts = State(initialValue: ArtifactsStore(client: client, instance: ref.instance))
    }

    var body: some View {
        ArtifactPageView(slug: ref.slug, artifacts: artifacts)
            .navigationTitle("\(ArtifactPageView.title(of: ref.slug, in: artifacts)) · \(ref.instance)")
            .toolbar {
                ToolbarItem(placement: .primaryAction) {
                    ArtifactDownloadButton(slug: ref.slug, artifacts: artifacts, saver: saver)
                }
            }
            .popoutFullScreen()
            .documentSaver(saver)
            .task {
                await artifacts.refresh()
                await artifacts.load(ref.slug)
                while !Task.isCancelled {
                    do {
                        try await Task.sleep(for: .seconds(3))
                    } catch {
                        break
                    }
                    await artifacts.follow()
                }
            }
    }
}
