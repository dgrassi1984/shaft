import Foundation

/// Whether closing a thread asks first: Settings → General, on this device, on until turned off.
enum CloseConfirmation {
    static let storageKey = "threads.confirmClose"

    static var asks: Bool { UserDefaults.standard.object(forKey: storageKey) as? Bool ?? true }
}
