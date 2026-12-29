import SwiftUI
import QuartzCore
#if os(macOS)
import AppKit
#elseif os(iOS)
import UIKit
#endif

#if os(macOS) || os(iOS)
struct PulsingSymbol: View {
    let name: String
    let pointSize: CGFloat
    let tint: Color
    var medium = false
    @Environment(\.self) private var environment

    var body: some View {
        // Keep SwiftUI's symbol size and baseline. Only the overlay draws.
        Image(systemName: name)
            .hidden()
            .overlay {
                PulseOverlay(style: PulseStyle(name: name, pointSize: pointSize, medium: medium,
                                               tint: tint.resolve(in: environment).cgColor),
                             animates: !environment.accessibilityReduceMotion)
            }
            .allowsHitTesting(false)
            .accessibilityHidden(true)
    }
}

private struct PulseStyle: Equatable {
    let name: String
    let pointSize: CGFloat
    let medium: Bool
    let tint: CGColor
}

private func syncPulseAnimation(_ layer: CALayer?, animates: Bool) {
    guard let layer else { return }
    let key = "pulse"
    guard animates else {
        layer.removeAnimation(forKey: key)
        return
    }
    guard layer.animation(forKey: key) == nil else { return }
    // Layer opacity runs on the render server even when another window covers this one.
    let pulse = CABasicAnimation(keyPath: "opacity")
    pulse.fromValue = 1
    pulse.toValue = 0.35
    pulse.duration = 0.65
    pulse.timingFunction = CAMediaTimingFunction(name: .easeInEaseOut)
    pulse.autoreverses = true
    pulse.repeatCount = .infinity
    pulse.isRemovedOnCompletion = false
    layer.add(pulse, forKey: key)
}

#if os(macOS)
private struct PulseOverlay: NSViewRepresentable {
    let style: PulseStyle
    let animates: Bool

    func makeNSView(context: Context) -> PulseImageView {
        let view = PulseImageView(frame: .zero)
        view.wantsLayer = true
        view.imageScaling = .scaleProportionallyUpOrDown
        return view
    }

    func updateNSView(_ view: PulseImageView, context: Context) {
        if view.style != style {
            view.style = style
            let config = NSImage.SymbolConfiguration(pointSize: style.pointSize,
                                                     weight: style.medium ? .medium : .regular)
            view.image = NSImage(systemSymbolName: style.name, accessibilityDescription: nil)?
                .withSymbolConfiguration(config)
            view.contentTintColor = NSColor(cgColor: style.tint)
        }
        view.pulses = animates
        view.updatePulse()
    }

    func sizeThatFits(_ proposal: ProposedViewSize, nsView: PulseImageView, context: Context) -> CGSize? {
        guard let width = proposal.width, let height = proposal.height else { return nil }
        return CGSize(width: width, height: height)
    }
}

private final class PulseImageView: NSImageView {
    var style: PulseStyle?
    var pulses = false

    override func viewDidMoveToWindow() {
        super.viewDidMoveToWindow()
        updatePulse()
    }

    override func viewDidChangeBackingProperties() {
        super.viewDidChangeBackingProperties()
        updatePulse()
    }

    func updatePulse() {
        syncPulseAnimation(layer, animates: pulses && window != nil)
    }
}
#elseif os(iOS)
private struct PulseOverlay: UIViewRepresentable {
    let style: PulseStyle
    let animates: Bool

    func makeUIView(context: Context) -> PulseImageView {
        let view = PulseImageView(frame: .zero)
        view.contentMode = .scaleAspectFit
        return view
    }

    func updateUIView(_ view: PulseImageView, context: Context) {
        if view.style != style {
            view.style = style
            let config = UIImage.SymbolConfiguration(pointSize: style.pointSize,
                                                     weight: style.medium ? .medium : .regular)
            view.image = UIImage(systemName: style.name, withConfiguration: config)?.withRenderingMode(.alwaysTemplate)
            view.tintColor = UIColor(cgColor: style.tint)
        }
        view.pulses = animates
        view.updatePulse()
    }

    func sizeThatFits(_ proposal: ProposedViewSize, uiView: PulseImageView, context: Context) -> CGSize? {
        guard let width = proposal.width, let height = proposal.height else { return nil }
        return CGSize(width: width, height: height)
    }
}

private final class PulseImageView: UIImageView {
    var style: PulseStyle?
    var pulses = false

    override init(frame: CGRect) {
        super.init(frame: frame)
        NotificationCenter.default.addObserver(self, selector: #selector(updatePulse),
                                               name: UIApplication.didBecomeActiveNotification, object: nil)
    }

    required init?(coder: NSCoder) { nil }

    override func didMoveToWindow() {
        super.didMoveToWindow()
        updatePulse()
    }

    @objc func updatePulse() {
        syncPulseAnimation(layer, animates: pulses && window != nil)
    }
}
#endif
#endif
