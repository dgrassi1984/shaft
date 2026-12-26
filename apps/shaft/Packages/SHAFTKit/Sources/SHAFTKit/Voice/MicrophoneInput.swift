import AVFoundation
#if os(macOS)
import CoreAudio
#endif

/// The microphone in use and its level, as one string: with another one, how loud a voice is heard says nothing of how
/// loud it was (`MannerTracker`). Nil when the system does not say.
enum MicrophoneInput {
    /// The level in steps this wide, so that it does not count as another one for a hair.
    private static let step = 0.05

    static func current() -> String? {
        #if os(macOS)
        var device = AudioObjectID(kAudioObjectUnknown)
        guard read(AudioObjectID(kAudioObjectSystemObject), kAudioHardwarePropertyDefaultInputDevice,
                   kAudioObjectPropertyScopeGlobal, into: &device), device != kAudioObjectUnknown else { return nil }
        var volume: Float32 = -1
        // Some devices have one level, others one for each channel, others none.
        if !read(device, kAudioDevicePropertyVolumeScalar, kAudioObjectPropertyScopeInput, into: &volume) {
            _ = read(device, kAudioDevicePropertyVolumeScalar, kAudioObjectPropertyScopeInput, element: 1, into: &volume)
        }
        var source: UInt32 = 0
        _ = read(device, kAudioDevicePropertyDataSource, kAudioObjectPropertyScopeInput, into: &source)
        return "\(uid(of: device) ?? String(device)) \(source) \(level(Double(volume)))"
        #else
        let session = AVAudioSession.sharedInstance()
        guard let port = session.currentRoute.inputs.first else { return nil }
        let source = port.selectedDataSource?.dataSourceID.stringValue ?? "-"
        return "\(port.uid) \(source) \(level(session.isInputGainSettable ? Double(session.inputGain) : -1))"
        #endif
    }

    static func level(_ value: Double) -> Int { Int((value / step).rounded()) }

    #if os(macOS)
    private static func read<Value: BitwiseCopyable>(_ object: AudioObjectID, _ selector: AudioObjectPropertySelector,
                                                     _ scope: AudioObjectPropertyScope,
                                                     element: AudioObjectPropertyElement = kAudioObjectPropertyElementMain,
                                                     into value: inout Value) -> Bool {
        var address = AudioObjectPropertyAddress(mSelector: selector, mScope: scope, mElement: element)
        guard AudioObjectHasProperty(object, &address) else { return false }
        var size = UInt32(MemoryLayout<Value>.size)
        return AudioObjectGetPropertyData(object, &address, 0, nil, &size, &value) == noErr
    }

    private static func uid(of device: AudioObjectID) -> String? {
        var address = AudioObjectPropertyAddress(mSelector: kAudioDevicePropertyDeviceUID,
                                                 mScope: kAudioObjectPropertyScopeGlobal,
                                                 mElement: kAudioObjectPropertyElementMain)
        var uid: Unmanaged<CFString>?
        var size = UInt32(MemoryLayout<Unmanaged<CFString>?>.size)
        guard AudioObjectGetPropertyData(device, &address, 0, nil, &size, &uid) == noErr else { return nil }
        return uid?.takeRetainedValue() as String?
    }
    #endif
}
