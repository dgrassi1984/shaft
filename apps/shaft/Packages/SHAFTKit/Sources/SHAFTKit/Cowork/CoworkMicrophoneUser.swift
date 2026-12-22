/// Which other processes taking microphone input should pause Co-work.
public enum CoworkMicrophoneUser {
    private static let ignored: Set<String> = [
        "com.apple.corespeech",
        "com.apple.corespeechd",
        "com.apple.corespeechd_system",
        "com.apple.speechrecognitioncore.speechrecognitiond",
        "com.apple.accessibility.heard",
    ]

    public static func counts(bundleID: String?) -> Bool {
        guard let bundleID else { return true }
        return !ignored.contains(bundleID.lowercased())
    }

    /// The first qualifying process among those already taking input, excluding SHAFT itself.
    public static func first<Process>(in processes: some Sequence<Process>,
                                      bundleID: (Process) -> String?) -> Process? {
        processes.first { counts(bundleID: bundleID($0)) }
    }
}
