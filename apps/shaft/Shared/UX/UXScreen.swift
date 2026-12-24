import SHAFTKit
import SwiftUI

extension View {
    /// This view is a screen of the interaction log: when it shows, when it goes, and how long it was in front. The
    /// name is written in the source, never made from what the screen shows.
    func uxScreen(_ name: UXWord) -> some View { modifier(UXScreenModifier(name: name)) }
}

private struct UXScreenModifier: ViewModifier {
    let name: UXWord
    @State private var token: UUID?

    func body(content: Content) -> some View {
        content
            .onAppear { if token == nil { token = UXLog.shared.screenIn(name) } }
            .onChange(of: name) {
                UXLog.shared.screenOut(token)
                token = UXLog.shared.screenIn(name)
            }
            .onDisappear {
                UXLog.shared.screenOut(token)
                token = nil
            }
    }
}
