#if os(iOS)
@preconcurrency import AVFoundation
import Combine
import SwiftUI
import UIKit

/// A video-only session, independent of the microphone and the voice audio graph.
private final class VoiceCamera: NSObject, AVCapturePhotoCaptureDelegate, @unchecked Sendable {
    let session = AVCaptureSession()
    let device = AVCaptureDevice.default(.builtInWideAngleCamera, for: .video, position: .back)
    private let output = AVCapturePhotoOutput()
    private let queue = DispatchQueue(label: "shaft.voice.camera")
    private var completion: (@MainActor @Sendable (Data?) -> Void)?
    private var capturedData: Data?

    func start(_ ready: @escaping @MainActor @Sendable (Bool) -> Void) {
        queue.async {
            guard let device = self.device, let input = try? AVCaptureDeviceInput(device: device) else {
                Task { @MainActor in ready(false) }
                return
            }
            self.session.automaticallyConfiguresApplicationAudioSession = false
            self.session.beginConfiguration()
            self.session.sessionPreset = .photo
            guard self.session.canAddInput(input), self.session.canAddOutput(self.output) else {
                self.session.commitConfiguration()
                Task { @MainActor in ready(false) }
                return
            }
            self.session.addInput(input)
            self.session.addOutput(self.output)
            self.session.commitConfiguration()
            self.session.startRunning()
            let running = self.session.isRunning
            Task { @MainActor in ready(running) }
        }
    }

    func stop() {
        queue.async {
            self.completion = nil
            self.capturedData = nil
            self.session.stopRunning()
        }
    }

    func capture(angle: CGFloat, completion: @escaping @MainActor @Sendable (Data?) -> Void) {
        queue.async {
            guard self.session.isRunning, let connection = self.output.connection(with: .video) else {
                Task { @MainActor in completion(nil) }
                return
            }
            if connection.isVideoRotationAngleSupported(angle) { connection.videoRotationAngle = angle }
            self.completion = completion
            self.capturedData = nil
            self.output.capturePhoto(with: AVCapturePhotoSettings(), delegate: self)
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
        view.previewLayer.videoGravity = .resizeAspectFill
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
    var onShutter: () -> Void
    var onCapture: (UIImage) -> Void
    var onFailure: () -> Void
    var onClose: () -> Void
    @State private var camera = VoiceCamera()
    @State private var rotation: AVCaptureDevice.RotationCoordinator?
    @State private var active = false
    @State private var ready = false
    @State private var taking = false
    @State private var failure: String?

    var body: some View {
        VStack {
            HStack {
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
                Button {
                    taking = true
                    onShutter()
                    camera.capture(angle: rotation?.videoRotationAngleForHorizonLevelCapture ?? 0) { data in
                        guard active, failure == nil else { return }
                        if let data, let image = UIImage(data: data) {
                            onCapture(image)
                        } else {
                            failure = String(localized: "Could not take the photo.")
                        }
                    }
                } label: {
                    Image(systemName: "circle.inset.filled")
                        .font(.system(size: 72))
                }
                .accessibilityLabel("Take photo")
                .disabled(!ready || rotation == nil || taking)
                .padding()
            }
            Spacer()
        }
        .foregroundStyle(.white)
        .background(.black)
        .onAppear {
            active = true
            camera.start { running in
                ready = running
                if !running { failure = String(localized: "Could not start the camera.") }
            }
        }
        .onDisappear {
            active = false
            camera.stop()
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
}
#endif
