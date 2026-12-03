import AppKit
import SHAFTKit
import SwiftUI

/// Which artifact a window shows. Opening the same artifact again brings its window forward.
struct ArtifactWindowRef: Codable, Hashable {
    static let windowID = "artifact"
    let instance: String
    let slug: String
}

/// A resizable window for an artifact from the inspector. It can enter and leave full screen and follows the
/// instance's changes every 3 s.
struct ArtifactWindow: View {
    let ref: ArtifactWindowRef
    @State private var artifacts: ArtifactsStore
    @State private var window: NSWindow?
    @State private var fullScreen = false

    init(client: APIClient, ref: ArtifactWindowRef) {
        self.ref = ref
        _artifacts = State(initialValue: ArtifactsStore(client: client, instance: ref.instance))
    }

    var body: some View {
        ArtifactPageView(slug: ref.slug, artifacts: artifacts)
            .navigationTitle("\(ArtifactPageView.title(of: ref.slug, in: artifacts)) · \(ref.instance)")
            .background(WindowReader { found in
                guard let found, window !== found else { return }
                window = found
                fullScreen = found.styleMask.contains(.fullScreen)
            })
            .toolbar {
                ToolbarItem(placement: .primaryAction) {
                    Button {
                        window?.toggleFullScreen(nil)
                    } label: {
                        Label(fullScreen ? "Exit Full Screen" : "Enter Full Screen",
                              systemImage: fullScreen ? "arrow.down.right.and.arrow.up.left"
                                                      : "arrow.up.left.and.arrow.down.right")
                    }
                }
            }
            .onExitCommand {
                if let window, window.styleMask.contains(.fullScreen) { window.toggleFullScreen(nil) }
            }
            .onReceive(NotificationCenter.default.publisher(for: NSWindow.didEnterFullScreenNotification)) { note in
                if let window, note.object as? NSWindow === window { fullScreen = true }
            }
            .onReceive(NotificationCenter.default.publisher(for: NSWindow.didExitFullScreenNotification)) { note in
                if let window, note.object as? NSWindow === window { fullScreen = false }
            }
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
