import SHAFTKit
import SwiftUI

extension View {
    /// This view is a screen of the interaction log: when it shows, when it goes, and how long it was in front. The
    /// name is written in the source, never made from what the screen shows.
    func uxScreen(_ name: UXWord) -> some View { modifier(UXScreenModifier(name: name, visible: true)) }

    func uxScreen(_ name: UXWord, visible: Bool) -> some View {
        modifier(UXScreenModifier(name: name, visible: visible))
    }
}

private struct UXScreenModifier: ViewModifier {
    let name: UXWord
    let visible: Bool
    @Environment(\.pageChrome) private var chrome
    @State private var appeared = false
    @State private var token: UUID?

    private var shown: UXWord? { visible && chrome != .hidden ? name : nil }

    func body(content: Content) -> some View {
        content
            .onAppear {
                guard !appeared else { return }
                appeared = true
                token = shown.flatMap { UXLog.shared.screenIn($0) }
            }
            .onChange(of: shown) {
                guard appeared else { return }
                UXLog.shared.screenOut(token)
                token = shown.flatMap { UXLog.shared.screenIn($0) }
            }
            .onDisappear {
                appeared = false
                UXLog.shared.screenOut(token)
                token = nil
            }
    }
}
