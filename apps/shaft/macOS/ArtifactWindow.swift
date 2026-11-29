import AppKit
import SHAFTKit
import SwiftUI

/// Which artifact a full-screen window shows: one window per artifact (opening it again brings that window forward).
struct ArtifactWindowRef: Codable, Hashable {
    static let windowID = "artifact"
    let instance: String
    let slug: String
}

/// An artifact on the whole screen, from the inspector's ⤢ button: its own window, which goes full screen as it opens
/// and closes when it leaves full screen (Esc, ⌃⌘F or the green button), back to the chat it came from. The page is
/// shown exactly as in the inspector (ArtifactPageView, its sandboxed ArtifactWebView) and follows the instance's
/// changes the same way, every 3 s.
struct ArtifactWindow: View {
    let ref: ArtifactWindowRef
    @State private var artifacts: ArtifactsStore
    @State private var window: NSWindow?
    @Environment(\.dismissWindow) private var dismissWindow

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
                DispatchQueue.main.async {
                    if !found.styleMask.contains(.fullScreen) { found.toggleFullScreen(nil) }
                }
            })
            .onExitCommand { window?.toggleFullScreen(nil) }
            .onReceive(NotificationCenter.default.publisher(for: NSWindow.didExitFullScreenNotification)) { note in
                if let window, note.object as? NSWindow === window {
                    dismissWindow(id: ArtifactWindowRef.windowID, value: ref)
                }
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
