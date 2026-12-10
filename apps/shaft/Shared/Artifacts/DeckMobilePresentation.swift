#if os(iOS)
import SHAFTKit
import SwiftUI

extension View {
    func deckPresentation(isPresented: Binding<Bool>, slug: String, artifacts: ArtifactsStore,
                          editor: DeckHost) -> some View {
        fullScreenCover(isPresented: isPresented, onDismiss: { editor.setMode(.edit) }) {
            DeckMobilePresentation(slug: slug, artifacts: artifacts, editor: editor)
        }
    }
}

private struct DeckMobilePresentation: View {
    let slug: String
    let artifacts: ArtifactsStore
    let editor: DeckHost
    @Environment(\.dismiss) private var dismiss
    @State private var host = DeckHost()
    @State private var initialSlide: DeckJump?
    @State private var awakeReason = "deck-\(UUID())"

    var body: some View {
        ZStack(alignment: .topTrailing) {
            ArtifactPageView(slug: slug, artifacts: artifacts, deck: host, deckJump: initialSlide,
                             onDeckMessage: { host.receive($0, present: { on, _ in if !on { dismiss() } }) },
                             presenting: true)
                .ignoresSafeArea()
            Button { dismiss() } label: {
                Image(systemName: "xmark")
                    .frame(width: 44, height: 44)
                    .background(.black.opacity(0.65), in: Circle())
                    .foregroundStyle(.white)
            }
            .buttonStyle(.plain)
            .keyboardShortcut(.cancelAction)
            .accessibilityLabel(Text(String(localized: "Exit presentation", table: "Deck")))
            .padding()
        }
        .statusBarHidden(true)
        .persistentSystemOverlays(.hidden)
        .onAppear {
            host.setMode(.present)
            if let slide = editor.position?.slide, !slide.isEmpty {
                initialSlide = DeckJump(slide: slide)
            }
            ScreenAwake.shared.hold(awakeReason)
        }
        .onDisappear {
            if let slide = host.position?.slide, !slide.isEmpty {
                editor.jump = DeckJump(slide: slide)
            }
            ScreenAwake.shared.release(awakeReason)
        }
    }
}
#endif
