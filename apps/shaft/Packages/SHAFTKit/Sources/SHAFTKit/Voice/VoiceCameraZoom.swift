import AVFoundation
import Foundation

public struct VoiceCameraZoom {
    private let range: ClosedRange<CGFloat>
    private let displayMultiplier: CGFloat

    public init(available: ClosedRange<CGFloat>, recommended: ClosedRange<CGFloat>?, displayMultiplier: CGFloat) {
        let lower = max(available.lowerBound, recommended?.lowerBound ?? available.lowerBound)
        let upper = min(available.upperBound, recommended?.upperBound ?? available.upperBound)
        range = lower <= upper ? lower...upper : available
        self.displayMultiplier = displayMultiplier
    }

    public var initialFactor: CGFloat { clamped(1 / displayMultiplier) }

    public func pinched(from factor: CGFloat, magnification: CGFloat) -> CGFloat {
        clamped(factor * magnification)
    }

    public func label(for factor: CGFloat, locale: Locale = .current) -> String {
        Double(factor * displayMultiplier).formatted(.number.precision(.fractionLength(0...1)).locale(locale)) + "x"
    }

    private func clamped(_ factor: CGFloat) -> CGFloat {
        min(max(factor, range.lowerBound), range.upperBound)
    }
}

public enum VoiceCameraFlash {
    public static func selected(_ stored: Int, supported: [AVCaptureDevice.FlashMode]) -> AVCaptureDevice.FlashMode {
        supported.first { $0.rawValue == stored } ?? .off
    }
}
