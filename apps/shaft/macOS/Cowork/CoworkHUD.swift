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
        var refusal = false
        var instance = ""
        var text = ""
    }

    func show(_ cue: CoworkCue, instance: String, text: String) {
        model.refusal = false
        model.cue = cue
        model.instance = instance
        model.text = String(text.split(whereSeparator: \.isWhitespace).prefix(10).joined(separator: " "))
        present(width: 360, height: 54, seconds: cue == .sent ? 1.5 : 600)
    }

    func showRefusal(_ reason: String) {
        model.refusal = true
        model.text = reason
        present(width: 440, height: 100, seconds: 4)
    }

    private func present(width: CGFloat, height: CGFloat, seconds: Double) {
        let panel = self.panel ?? make()
        panel.setContentSize(NSSize(width: width, height: height))
        place(panel)
        panel.orderFrontRegardless()
        hide?.cancel()
        // "Listening" stays exactly as long as it listens (hideNow); "Sent" for a moment. The listening one has a
        // long safety limit only, should its end never come.
        hide = Task { [weak self] in
            do { try await Task.sleep(for: .seconds(seconds)) } catch { return }
            self?.panel?.orderOut(nil)
        }
    }

    func hideNow() {
        guard !model.refusal else { return }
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
            Image(systemName: model.refusal ? "exclamationmark.triangle.fill" : model.cue == .heard ? "ear.fill" : "checkmark.circle.fill")
                .font(.title2)
                .foregroundStyle(model.refusal ? Color.warning : Color.brand)
            VStack(alignment: .leading, spacing: 2) {
                Text(model.refusal ? "Co-work can't listen now" : model.cue == .heard ? "\(model.instance) is listening" : "Sent to \(model.instance)")
                    .font(.headline)
                if !model.text.isEmpty {
                    Text(model.text).font(.caption).foregroundStyle(Color.textSecondary).lineLimit(model.refusal ? 3 : 1)
                }
            }
            Spacer(minLength: 0)
        }
        .padding(.horizontal, Design.Space.s16)
        .frame(width: model.refusal ? 440 : 360, height: model.refusal ? 100 : 54)
        .background(.regularMaterial, in: RoundedRectangle(cornerRadius: Design.Radius.card, style: .continuous))
        .accessibilityElement(children: .combine)
    }
}
