#if os(iOS)
import AVFoundation
import SwiftUI
import UIKit
import UniformTypeIdentifiers

/// System camera sheet for shooting a single still photo into the composer draft. The caller closes the cover in
/// `onCapture` and `onCancel`, since `UIImagePickerController` does not dismiss itself.
struct CameraPicker: UIViewControllerRepresentable {
    var onCapture: (UIImage) -> Void
    var onCancel: () -> Void

    func makeUIViewController(context: Context) -> UIImagePickerController {
        let picker = UIImagePickerController()
        picker.sourceType = .camera
        picker.mediaTypes = [UTType.image.identifier]
        picker.cameraCaptureMode = .photo
        picker.delegate = context.coordinator
        return picker
    }

    func updateUIViewController(_ uiViewController: UIImagePickerController, context: Context) {
        context.coordinator.parent = self
    }

    func makeCoordinator() -> Coordinator { Coordinator(parent: self) }

    @MainActor
    final class Coordinator: NSObject, UIImagePickerControllerDelegate, UINavigationControllerDelegate {
        var parent: CameraPicker

        init(parent: CameraPicker) {
            self.parent = parent
        }

        func imagePickerController(
            _ picker: UIImagePickerController,
            didFinishPickingMediaWithInfo info: [UIImagePickerController.InfoKey: Any]
        ) {
            if let image = info[.originalImage] as? UIImage {
                parent.onCapture(image)
            } else {
                parent.onCancel()
            }
        }

        func imagePickerControllerDidCancel(_ picker: UIImagePickerController) {
            parent.onCancel()
        }
    }
}

/// Camera availability and permission state for the composer's Take Photo action.
@MainActor
enum CameraAccess {
    static var isAuthorized: Bool { AVCaptureDevice.authorizationStatus(for: .video) == .authorized }

    /// Whether this device has a camera the system picker can present (false in the simulator and on devices without
    /// one).
    static var isAvailable: Bool { UIImagePickerController.isSourceTypeAvailable(.camera) }

    /// Ask for camera access if the system has not prompted yet; otherwise report the existing decision so the
    /// composer can either open the camera or offer Settings.
    static func request() async -> Bool {
        switch AVCaptureDevice.authorizationStatus(for: .video) {
        case .authorized:
            return true
        case .notDetermined:
            return await AVCaptureDevice.requestAccess(for: .video)
        case .denied, .restricted:
            return false
        @unknown default:
            return false
        }
    }

    /// SHAFT's page in the system Settings app, where denied camera permission can be turned back on.
    static var settingsURL: URL? { URL(string: UIApplication.openSettingsURLString) }
}

extension View {
    func cameraPermissionAlert(denied: Binding<Bool>) -> some View {
        alert("Camera access is off", isPresented: denied) {
            Button("Open Settings") {
                if let url = CameraAccess.settingsURL { UIApplication.shared.open(url) }
            }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text("To take a photo here, allow SHAFT to use the camera in Settings.")
        }
    }
}
#endif
