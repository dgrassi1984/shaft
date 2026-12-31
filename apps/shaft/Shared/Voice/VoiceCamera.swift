#if os(iOS)
@preconcurrency import AVFoundation
import Combine
import SHAFTKit
import SwiftUI
import UIKit

/// A video-only session, independent of the microphone and the voice audio graph.
private final class VoiceCamera: NSObject, AVCapturePhotoCaptureDelegate, @unchecked Sendable {
    let session = AVCaptureSession()
    let device = [AVCaptureDevice.DeviceType.builtInTripleCamera, .builtInDualWideCamera,
                  .builtInDualCamera, .builtInWideAngleCamera].lazy.compactMap {
        AVCaptureDevice.default($0, for: .video, position: .back)
    }.first
    private let output = AVCapturePhotoOutput()
    private let queue = DispatchQueue(label: "shaft.voice.camera")
    private var completion: (@MainActor @Sendable (Data?) -> Void)?
    private var capturedData: Data?
    private var pinchStart: CGFloat = 1
    private var flashChanged: (@MainActor @Sendable ([AVCaptureDevice.FlashMode]) -> Void)?

    func start(_ ready: @escaping @MainActor @Sendable (String?) -> Void,
               flashChanged: @escaping @MainActor @Sendable ([AVCaptureDevice.FlashMode]) -> Void) {
        queue.async {
            guard let device = self.device, let input = try? AVCaptureDeviceInput(device: device) else {
                DispatchQueue.main.async { ready(nil) }
                return
            }
            self.session.automaticallyConfiguresApplicationAudioSession = false
            self.session.beginConfiguration()
            self.session.sessionPreset = .photo
            guard self.session.canAddInput(input), self.session.canAddOutput(self.output) else {
                self.session.commitConfiguration()
                DispatchQueue.main.async { ready(nil) }
                return
            }
            self.session.addInput(input)
            self.session.addOutput(self.output)
            self.session.commitConfiguration()
            self.session.startRunning()
            guard self.session.isRunning else {
                DispatchQueue.main.async { ready(nil) }
                return
            }
            let zoom = self.zoomRange(for: device)
            let label = self.applyZoom(zoom.initialFactor, on: device, in: zoom)
            if device.hasFlash {
                self.flashChanged = flashChanged
                // Observe the Objective-C keys. The Swift supported modes array is an overlay.
                self.output.addObserver(self, forKeyPath: "supportedFlashModes", options: [], context: nil)
                device.addObserver(self, forKeyPath: "flashAvailable", options: [], context: nil)
                self.publishFlashModes()
            }
            DispatchQueue.main.async { ready(label) }
        }
    }

    func stop() {
        queue.async {
            if self.flashChanged != nil {
                self.output.removeObserver(self, forKeyPath: "supportedFlashModes")
                self.device?.removeObserver(self, forKeyPath: "flashAvailable")
                self.flashChanged = nil
            }
            self.completion = nil
            self.capturedData = nil
            self.session.stopRunning()
        }
    }

    override func observeValue(forKeyPath keyPath: String?, of object: Any?,
                               change: [NSKeyValueChangeKey: Any]?, context: UnsafeMutableRawPointer?) {
        if keyPath == "supportedFlashModes" || keyPath == "flashAvailable" {
            queue.async { self.publishFlashModes() }
        } else {
            super.observeValue(forKeyPath: keyPath, of: object, change: change, context: context)
        }
    }

    private var availableFlashModes: [AVCaptureDevice.FlashMode] {
        guard let device, device.hasFlash, device.isFlashAvailable else { return [] }
        return output.supportedFlashModes
    }

    private func publishFlashModes() {
        guard let flashChanged else { return }
        let modes = availableFlashModes
        DispatchQueue.main.async { flashChanged(modes) }
    }

    enum ZoomChange: Sendable {
        case pinch(CGFloat, starting: Bool)
        case reset
        case step(CGFloat)
    }

    func zoom(_ change: ZoomChange, updated: @escaping @MainActor @Sendable (String) -> Void) {
        queue.async {
            guard self.session.isRunning, self.completion == nil, let device = self.device else { return }
            let zoom = self.zoomRange(for: device)
            let factor: CGFloat
            switch change {
            case let .pinch(magnification, starting):
                if starting { self.pinchStart = device.videoZoomFactor }
                factor = zoom.pinched(from: self.pinchStart, magnification: magnification)
            case .reset:
                factor = zoom.initialFactor
            case let .step(magnification):
                factor = zoom.pinched(from: device.videoZoomFactor, magnification: magnification)
            }
            let label = self.applyZoom(factor, on: device, in: zoom)
            DispatchQueue.main.async { updated(label) }
        }
    }

    private func zoomRange(for device: AVCaptureDevice) -> VoiceCameraZoom {
        VoiceCameraZoom(available: device.minAvailableVideoZoomFactor...device.maxAvailableVideoZoomFactor,
                        recommended: device.activeFormat.systemRecommendedVideoZoomRange,
                        displayMultiplier: device.displayVideoZoomFactorMultiplier)
    }

    private func applyZoom(_ factor: CGFloat, on device: AVCaptureDevice, in zoom: VoiceCameraZoom) -> String {
        if (try? device.lockForConfiguration()) != nil {
            device.videoZoomFactor = factor
            device.unlockForConfiguration()
        }
        return zoom.label(for: device.videoZoomFactor)
    }

    func capture(angle: CGFloat, flash: Int, completion: @escaping @MainActor @Sendable (Data?) -> Void) {
        queue.async {
            guard self.session.isRunning, let connection = self.output.connection(with: .video) else {
                Task { @MainActor in completion(nil) }
                return
            }
            if connection.isVideoRotationAngleSupported(angle) { connection.videoRotationAngle = angle }
            self.completion = completion
            self.capturedData = nil
            let settings = AVCapturePhotoSettings()
            let mode = VoiceCameraFlash.selected(flash, supported: self.availableFlashModes)
            if self.output.supportedFlashModes.contains(mode) { settings.flashMode = mode }
            self.output.capturePhoto(with: settings, delegate: self)
        }
    }

    func photoOutput(_ output: AVCapturePhotoOutput, didFinishProcessingPhoto photo: AVCapturePhoto,
                     error: (any Error)?) {
        let data = error == nil ? photo.fileDataRepresentation() : nil
        queue.async { self.capturedData = data }
    }

    func photoOutput(_ output: AVCapturePhotoOutput, didFinishCaptureFor resolvedSettings: AVCaptureResolvedPhotoSettings,
                     error: (any Error)?) {
        let succeeded = error == nil
        queue.async {
            let completion = self.completion
            let data = succeeded ? self.capturedData : nil
            self.completion = nil
            self.capturedData = nil
            Task { @MainActor in completion?(data) }
        }
    }
}

private struct VoiceCameraPreview: UIViewRepresentable {
    let camera: VoiceCamera
    @Binding var rotation: AVCaptureDevice.RotationCoordinator?

    final class Preview: UIView {
        override class var layerClass: AnyClass { AVCaptureVideoPreviewLayer.self }
        var previewLayer: AVCaptureVideoPreviewLayer { layer as! AVCaptureVideoPreviewLayer }
        var observation: NSKeyValueObservation?
    }

    func makeUIView(context: Context) -> Preview {
        let view = Preview()
        view.previewLayer.session = camera.session
        // Show the entire camera frame so the preview matches the photo.
        view.previewLayer.videoGravity = .resizeAspect
        if let device = camera.device {
            let coordinator = AVCaptureDevice.RotationCoordinator(device: device, previewLayer: view.previewLayer)
            view.observation = coordinator.observe(\.videoRotationAngleForHorizonLevelPreview, options: [.initial, .new]) {
                @Sendable [weak view] coordinator, _ in
                let angle = coordinator.videoRotationAngleForHorizonLevelPreview
                Task { @MainActor in
                    if let view, view.previewLayer.connection?.isVideoRotationAngleSupported(angle) == true {
                        view.previewLayer.connection?.videoRotationAngle = angle
                    }
                }
            }
            // The preview owns the rotation coordinator until its view is ready.
            Task { @MainActor in rotation = coordinator }
        }
        return view
    }

    func updateUIView(_ uiView: Preview, context: Context) {
        if let angle = rotation?.videoRotationAngleForHorizonLevelPreview,
           uiView.previewLayer.connection?.isVideoRotationAngleSupported(angle) == true {
            uiView.previewLayer.connection?.videoRotationAngle = angle
        }
    }
}

struct VoiceCameraView: View {
    var instruction: String? = nil
    var onShutter: () -> Void
    var onCapture: (UIImage, Data) -> Void
    var onFailure: () -> Void
    var onClose: () -> Void
    @AccessibilityFocusState(for: .voiceOver) private var instructionFocused: Bool
    @State private var camera = VoiceCamera()
    @State private var rotation: AVCaptureDevice.RotationCoordinator?
    @State private var active = false
    @State private var ready = false
    @State private var taking = false
    @State private var failure: String?
    @State private var zoomLabel = ""
    @GestureState private var pinching = false
    @State private var pinchStarted = false
    @AppStorage("voiceCameraFlash") private var storedFlash = AVCaptureDevice.FlashMode.off.rawValue
    @State private var flashModes: [AVCaptureDevice.FlashMode] = []

    var body: some View {
        VStack {
            HStack {
                if ready && failure == nil && flashModes.contains(where: { $0 != .off }) {
                    flashMenu
                        .disabled(taking)
                        .padding()
                }
                Spacer()
                Button("Close", action: onClose)
                    .padding()
            }
            Spacer()
            if let failure {
                Text(failure).padding()
            } else {
                VoiceCameraPreview(camera: camera, rotation: $rotation)
                    .clipped()
                    .opacity(ready ? 1 : 0)
                    .contentShape(Rectangle())
                    .gesture(pinch)
                    .overlay(alignment: .top) {
                        if let instruction {
                            Text(verbatim: instruction)
                                .font(.headline)
                                .lineLimit(3)
                                .multilineTextAlignment(.center)
                                .padding(10)
                                .background(.black, in: RoundedRectangle(cornerRadius: Design.Radius.card))
                                .padding(8)
                                .accessibilityAddTraits(.isHeader)
                                .accessibilityFocused($instructionFocused)
                                .onAppear { instructionFocused = true }
                        }
                    }
                    .clipped()
                    .overlay(alignment: .bottom) {
                        if ready && instruction == nil { zoomControl }
                    }
                if ready && instruction != nil { zoomControl }
                Button {
                    taking = true
                    onShutter()
                    camera.capture(angle: rotation?.videoRotationAngleForHorizonLevelCapture ?? 0,
                                   flash: storedFlash) { data in
                        guard active, failure == nil else { return }
                        if let data, let image = UIImage(data: data) {
                            onCapture(image, data)
                        } else {
                            failure = String(localized: "Could not take the photo.")
                        }
                    }
                } label: {
                    Image(systemName: "circle.inset.filled")
                        .font(.system(size: 72))
                }
                .accessibilityLabel(Text("Take photo", tableName: "PhotoRequest"))
                .disabled(!ready || rotation == nil || taking)
                .padding()
            }
            Spacer()
        }
        .foregroundStyle(.white)
        .background(.black)
        .onAppear {
            active = true
            camera.start { label in
                guard active else { return }
                if let label {
                    zoomLabel = label
                    ready = true
                } else {
                    failure = String(localized: "Could not start the camera.")
                }
            } flashChanged: { modes in
                if active { flashModes = modes }
            }
        }
        .onDisappear {
            active = false
            camera.stop()
        }
        .onChange(of: pinching) { _, pinching in
            if !pinching { pinchStarted = false }
        }
        .onChange(of: failure) { _, line in
            if line != nil {
                onFailure()
                camera.stop()
            }
        }
        .onReceive(NotificationCenter.default.publisher(for: AVCaptureSession.wasInterruptedNotification,
                                                        object: camera.session).receive(on: DispatchQueue.main)) { _ in
            failure = String(localized: "The camera was interrupted.")
        }
        .onReceive(NotificationCenter.default.publisher(for: AVCaptureSession.runtimeErrorNotification,
                                                        object: camera.session).receive(on: DispatchQueue.main)) { _ in
            failure = String(localized: "The camera stopped working.")
        }
    }

    private var pinch: some Gesture {
        MagnifyGesture()
            .updating($pinching) { _, pinching, _ in pinching = true }
            .onChanged { value in
                guard ready, !taking else { return }
                changeZoom(.pinch(value.magnification, starting: !pinchStarted))
                pinchStarted = true
            }
            .onEnded { _ in pinchStarted = false }
    }

    private var zoomControl: some View {
        Button { changeZoom(.reset) } label: {
            Text(zoomLabel)
                .monospacedDigit()
                .padding(8)
                .background(.black.opacity(0.7), in: Capsule())
        }
        .buttonStyle(.plain)
        .accessibilityLabel("Camera zoom")
        .accessibilityValue(Text(zoomLabel))
        .accessibilityAdjustableAction { direction in
            switch direction {
            case .increment: changeZoom(.step(1.25))
            case .decrement: changeZoom(.step(1 / 1.25))
            @unknown default: break
            }
        }
        .disabled(taking)
        .padding(.bottom, 8)
    }

    private func changeZoom(_ change: VoiceCamera.ZoomChange) {
        guard ready, !taking else { return }
        camera.zoom(change) { label in
            if active { zoomLabel = label }
        }
    }

    private var flashMenu: some View {
        Menu {
            ForEach([AVCaptureDevice.FlashMode.off, .on, .auto].filter(flashModes.contains), id: \.rawValue) { mode in
                Button(flashTitle(mode)) {
                    if !taking, flashModes.contains(mode) { storedFlash = mode.rawValue }
                }
            }
        } label: {
            Text(flashTitle(VoiceCameraFlash.selected(storedFlash, supported: flashModes)))
        }
    }

    private func flashTitle(_ mode: AVCaptureDevice.FlashMode) -> LocalizedStringKey {
        switch mode {
        case .on: "Flash on"
        case .auto: "Flash auto"
        default: "Flash off"
        }
    }
}
#endif
