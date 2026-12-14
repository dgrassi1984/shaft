import AppKit
import SwiftUI

/// A small panel near the top of the screen that confirms at once what Co-work did: "Listening" when the instance's
/// name began a request, "Sent" with the request's first words when it was taken. It never takes focus or clicks
/// (non-activating, ignores the mouse) and hides itself.
@MainActor
final class CoworkHUD {
    private var panel: NSPanel?
    private var hide: Task<Void, Never>?
    private let model = Model()

    @MainActor @Observable
    final class Model {
        var cue: CoworkCue = .heard
        var instance = ""
        var text = ""
    }

    func show(_ cue: CoworkCue, instance: String, text: String) {
        model.cue = cue
        model.instance = instance
        model.text = String(text.split(whereSeparator: \.isWhitespace).prefix(10).joined(separator: " "))
        let panel = self.panel ?? make()
        place(panel)
        panel.orderFrontRegardless()
        hide?.cancel()
        // "Listening" stays exactly as long as it listens (hideNow); "Sent" for a moment. The listening one has a
        // long safety limit only, should its end never come.
        hide = Task { [weak self] in
            do { try await Task.sleep(for: .seconds(cue == .sent ? 1.5 : 600)) } catch { return }
            self?.panel?.orderOut(nil)
        }
    }

    func hideNow() {
        hide?.cancel()
        hide = nil
        panel?.orderOut(nil)
    }

    private func make() -> NSPanel {
        let panel = NSPanel(contentRect: NSRect(x: 0, y: 0, width: 360, height: 54),
                            styleMask: [.nonactivatingPanel, .borderless], backing: .buffered, defer: true)
        panel.isFloatingPanel = true
        panel.level = .statusBar
        panel.hidesOnDeactivate = false
        panel.ignoresMouseEvents = true
        panel.backgroundColor = .clear
        panel.isOpaque = false
        panel.hasShadow = true
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary]
        panel.contentView = NSHostingView(rootView: CoworkHUDView(model: model))
        self.panel = panel
        return panel
    }

    private func place(_ panel: NSPanel) {
        guard let screen = NSScreen.main else { return }
        let frame = screen.visibleFrame
        panel.setFrameOrigin(NSPoint(x: frame.midX - panel.frame.width / 2, y: frame.maxY - panel.frame.height - 12))
    }
}

private struct CoworkHUDView: View {
    let model: CoworkHUD.Model

    var body: some View {
        HStack(spacing: Design.Space.s8) {
            Image(systemName: model.cue == .heard ? "ear.fill" : "checkmark.circle.fill")
                .font(.title2)
                .foregroundStyle(model.cue == .heard ? Color.brand : Color.brand)
            VStack(alignment: .leading, spacing: 2) {
                Text(model.cue == .heard ? "\(model.instance) is listening" : "Sent to \(model.instance)")
                    .font(.headline)
                if !model.text.isEmpty {
                    Text(model.text).font(.caption).foregroundStyle(Color.textSecondary).lineLimit(1)
                }
            }
            Spacer(minLength: 0)
        }
        .padding(.horizontal, Design.Space.s16)
        .frame(width: 360, height: 54)
        .background(.regularMaterial, in: RoundedRectangle(cornerRadius: Design.Radius.card, style: .continuous))
        .accessibilityElement(children: .combine)
    }
}
