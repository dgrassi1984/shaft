import Carbon.HIToolbox
import Foundation
import Observation
import SHAFTKit

/// Stored Co-work shortcuts, layout-aware display strings, live recording state, and Carbon registration errors.
@MainActor @Observable
final class CoworkShortcuts {
    private(set) var current: CoworkShortcutSet
    private var carbonErrors: [CoworkShortcutAction: String] = [:]
    private var symbolicConflicts: [CoworkShortcutAction: String] = [:]
    var registrationErrors: [CoworkShortcutAction: String] {
        carbonErrors.merging(symbolicConflicts) { _, symbolic in symbolic }
    }

    func setRegistrationError(_ message: String?, for action: CoworkShortcutAction) {
        if carbonErrors[action] != message { carbonErrors[action] = message }
    }

    func checkSymbolicHotKeys() {
        var array: Unmanaged<CFArray>?
        guard CopySymbolicHotKeys(&array) == noErr, let entries = array?.takeRetainedValue() as? [[String: Any]] else { return }
        let hotKeys = entries.compactMap { entry -> CoworkSymbolicHotKey? in
            guard let code = entry["kHISymbolicHotKeyCode"] as? UInt32,
                  let modifiers = entry["kHISymbolicHotKeyModifiers"] as? UInt32,
                  let enabled = entry["kHISymbolicHotKeyEnabled"] as? Bool else { return nil }
            return CoworkSymbolicHotKey(keyCode: code, modifiers: modifiers, enabled: enabled)
        }
        var conflicts: [CoworkShortcutAction: String] = [:]
        for action in CoworkShortcutAction.allCases {
            if current[action].isUsedByMacOS(symbolicHotKeys: hotKeys) {
                conflicts[action] = "macOS already uses this shortcut. Choose another, or turn it off in System Settings → Keyboard → Keyboard Shortcuts."
            }
        }
        symbolicConflicts = conflicts
    }

    var recordingAction: CoworkShortcutAction?
    private var layoutGeneration = 0

    private let defaults: UserDefaults
    @ObservationIgnored nonisolated(unsafe) private var layoutObserver: (any NSObjectProtocol)?

    init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
        self.current = CoworkShortcutSet.load(from: defaults)
        layoutObserver = DistributedNotificationCenter.default().addObserver(
            forName: Notification.Name(kTISNotifySelectedKeyboardInputSourceChanged as String),
            object: nil,
            queue: .main
        ) { [weak self] _ in
            MainActor.assumeIsolated { self?.layoutGeneration &+= 1 }
        }
    }

    deinit {
        if let layoutObserver {
            DistributedNotificationCenter.default().removeObserver(layoutObserver)
        }
    }

    var isRecording: Bool { recordingAction != nil }
    var isDefault: Bool { current.isDefault }

    var toggleDisplay: String { displayString(for: .toggle) }
    var holdDisplay: String { displayString(for: .hold) }
    var sendDisplay: String { displayString(for: .send) }

    func shortcut(for action: CoworkShortcutAction) -> CoworkShortcut {
        current[action]
    }

    func displayString(for action: CoworkShortcutAction) -> String {
        _ = layoutGeneration
        return current[action].displayString(keyName: KeyboardLayoutNames.keyName(for:))
    }

    @discardableResult
    func update(_ shortcut: CoworkShortcut, for action: CoworkShortcutAction) -> CoworkShortcutValidationError? {
        var next = current
        if let error = next.set(shortcut, for: action) { return error }
        current = next
        CoworkShortcutSet.save(shortcut, for: action, to: defaults)
        checkSymbolicHotKeys()
        return nil
    }

    func restoreDefaults() {
        current = .defaults
        CoworkShortcutSet.clear(in: defaults)
        checkSymbolicHotKeys()
    }
}

/// Carbon delivers these events on the app's event loop, including the release when SHAFT is in the background.
@MainActor
final class CoworkHotKeys {
    static let systemConflictMessage = "macOS or another app already uses this shortcut"

    private struct Snapshot {
        let enabled: Bool
        let mode: CoworkSession.Mode
        let shortcuts: CoworkShortcutSet
        let isRecording: Bool
        let canCancelTalk: Bool
    }

    private nonisolated static let signature: OSType = "SHCW".utf8.reduce(0) { $0 << 8 | OSType($1) }

    private let session: CoworkSession
    private var handler: EventHandlerRef?
    private var registrations: [CoworkShortcutAction: (shortcut: CoworkShortcut, ref: EventHotKeyRef)] = [:]
    private var cancelRegistrations: [UInt32: EventHotKeyRef] = [:]
    private var cancelKeysDown: Set<UInt32> = []
    private var probed: [CoworkShortcutAction: CoworkShortcut] = [:]
    private var wasRecording = false
    private var observing = false
    private var keysDown: Set<CoworkShortcutAction> = []

    init(session: CoworkSession) { self.session = session }

    func start() {
        guard handler == nil else { return }
        let types = [
            EventTypeSpec(eventClass: OSType(kEventClassKeyboard), eventKind: UInt32(kEventHotKeyPressed)),
            EventTypeSpec(eventClass: OSType(kEventClassKeyboard), eventKind: UInt32(kEventHotKeyReleased)),
        ]
        let result = InstallEventHandler(GetApplicationEventTarget(), { _, event, context in
            guard let event, let context else { return OSStatus(eventNotHandledErr) }
            var id = EventHotKeyID()
            let status = GetEventParameter(event, EventParamName(kEventParamDirectObject), EventParamType(typeEventHotKeyID),
                                           nil, MemoryLayout<EventHotKeyID>.size, nil, &id)
            guard status == noErr, id.signature == CoworkHotKeys.signature else {
                return OSStatus(eventNotHandledErr)
            }
            let pressed = GetEventKind(event) == UInt32(kEventHotKeyPressed)
            let keyID = id.id
            return MainActor.assumeIsolated {
                let hotKeys = Unmanaged<CoworkHotKeys>.fromOpaque(context).takeUnretainedValue()
                if let action = CoworkHotKeys.action(for: keyID) {
                    hotKeys.handle(action, pressed: pressed)
                } else if hotKeys.cancelRegistrations[keyID] != nil {
                    hotKeys.handleCancel(keyID, pressed: pressed)
                } else {
                    return OSStatus(eventNotHandledErr)
                }
                return noErr
            }
        }, types.count, types, Unmanaged.passUnretained(self).toOpaque(), &handler)
        guard result == noErr else {
            NSLog("SHAFT Co-work: hotkey handler registration failed (%d)", result)
            return
        }
        observing = true
        session.shortcuts.checkSymbolicHotKeys()
        observe()
    }

    func stop() {
        observing = false
        for action in Array(registrations.keys) { unregister(action) }
        unregisterCancelChords()
        probed.removeAll()
        wasRecording = false
        if let handler { RemoveEventHandler(handler) }
        handler = nil
    }

    private func observe() {
        guard observing else { return }
        let snapshot = withObservationTracking {
            Snapshot(
                enabled: session.enabled,
                mode: session.mode,
                shortcuts: session.shortcuts.current,
                isRecording: session.shortcuts.isRecording,
                canCancelTalk: session.canCancelTalk
            )
        } onChange: { [weak self] in
            Task { @MainActor in self?.observe() }
        }
        apply(snapshot)
    }

    private func apply(_ snapshot: Snapshot) {
        if snapshot.isRecording {
            for action in CoworkShortcutAction.allCases { unregister(action) }
            unregisterCancelChords()
            wasRecording = true
            return
        }
        if wasRecording {
            probed.removeAll()
            wasRecording = false
        }

        let active: Set<CoworkShortcutAction> = {
            var set: Set<CoworkShortcutAction> = [.toggle]
            if snapshot.enabled {
                set.insert(.hold)
                if snapshot.mode == .manual { set.insert(.send) }
            }
            return set
        }()

        // Unregister inactive or changed bindings first so swapped shortcuts never self-conflict.
        for action in CoworkShortcutAction.allCases {
            let desired = snapshot.shortcuts[action]
            if !active.contains(action) || registrations[action]?.shortcut != desired {
                unregister(action)
            }
        }

        applyCancelChords(snapshot.canCancelTalk && session.canCancelTalk ? snapshot.shortcuts.cancelChords : [])

        for action in CoworkShortcutAction.allCases {
            let desired = snapshot.shortcuts[action]
            if active.contains(action) {
                register(action, shortcut: desired)
                probed[action] = desired
            } else if probed[action] != desired {
                probe(action, shortcut: desired)
                probed[action] = desired
            }
        }
    }

    private func applyCancelChords(_ chords: [CoworkShortcut]) {
        let desired = Set(chords.map(Self.cancelID))
        // Keep a fired Esc registered through key-up so repeat events stay with SHAFT.
        for id in Array(cancelRegistrations.keys) where !desired.contains(id) && !cancelKeysDown.contains(id) {
            if let ref = cancelRegistrations.removeValue(forKey: id) { UnregisterEventHotKey(ref) }
        }
        for chord in chords {
            let id = Self.cancelID(chord)
            guard cancelRegistrations[id] == nil else { continue }
            var registration: EventHotKeyRef?
            let hotKeyID = EventHotKeyID(signature: Self.signature, id: id)
            let result = RegisterEventHotKey(chord.keyCode, chord.modifiers, hotKeyID, GetApplicationEventTarget(), 0, &registration)
            if let registration, result == noErr {
                cancelRegistrations[id] = registration
            } else {
                NSLog("SHAFT Co-work: cancel hotkey %@ registration failed (%d)", chord.displayString, result)
            }
        }
    }

    private func unregisterCancelChords() {
        for ref in cancelRegistrations.values { UnregisterEventHotKey(ref) }
        cancelRegistrations.removeAll()
        cancelKeysDown.removeAll()
    }

    private func updateCancelChords() {
        if session.shortcuts.isRecording {
            unregisterCancelChords()
        } else {
            applyCancelChords(session.canCancelTalk ? session.shortcuts.current.cancelChords : [])
        }
    }

    private func handleCancel(_ id: UInt32, pressed: Bool) {
        if pressed {
            guard cancelKeysDown.insert(id).inserted else { return }
            UXLog.shared.record(.control, "shortcut", ["action": .word("cowork_cancel"), "via": .word("key")])
            session.cancelTalk()
        } else {
            cancelKeysDown.remove(id)
        }
        updateCancelChords()
    }

    private nonisolated static func cancelID(_ chord: CoworkShortcut) -> UInt32 { 100 + chord.modifiers }

    #if DEBUG
    func devCancelTalk() -> String {
        guard let id = session.shortcuts.current.cancelChords.map(Self.cancelID)
            .first(where: { cancelRegistrations[$0] != nil }) else { return "not registered" }
        var hotKeyID = EventHotKeyID(signature: Self.signature, id: id)
        for kind in [kEventHotKeyPressed, kEventHotKeyReleased] {
            var event: EventRef?
            guard CreateEvent(nil, OSType(kEventClassKeyboard), UInt32(kind), GetCurrentEventTime(),
                              EventAttributes(kEventAttributeNone), &event) == noErr, let event else {
                return "registered, event creation failed"
            }
            defer { ReleaseEvent(event) }
            guard SetEventParameter(event, EventParamName(kEventParamDirectObject), EventParamType(typeEventHotKeyID),
                                    MemoryLayout<EventHotKeyID>.size, &hotKeyID) == noErr,
                  SendEventToEventTarget(event, GetApplicationEventTarget()) == noErr else {
                return "registered, event delivery failed"
            }
        }
        return "registered and fired"
    }
    #endif

    private func register(_ action: CoworkShortcutAction, shortcut: CoworkShortcut) {
        if registrations[action]?.shortcut == shortcut {
            setRegistrationError(nil, for: action)
            return
        }
        var registration: EventHotKeyRef?
        let id = EventHotKeyID(signature: Self.signature, id: Self.hotKeyID(for: action))
        let result = RegisterEventHotKey(shortcut.keyCode, shortcut.modifiers, id, GetApplicationEventTarget(), 0, &registration)
        if let registration, result == noErr {
            registrations[action] = (shortcut, registration)
            setRegistrationError(nil, for: action)
        } else {
            NSLog("SHAFT Co-work: hotkey %@ registration failed (%d)", action.rawValue, result)
            setRegistrationError(Self.systemConflictMessage, for: action)
        }
    }

    /// Check whether an inactive shortcut is free in Carbon without keeping it registered.
    private func probe(_ action: CoworkShortcutAction, shortcut: CoworkShortcut) {
        var registration: EventHotKeyRef?
        let id = EventHotKeyID(signature: Self.signature, id: Self.hotKeyID(for: action))
        let result = RegisterEventHotKey(shortcut.keyCode, shortcut.modifiers, id, GetApplicationEventTarget(), 0, &registration)
        if let registration, result == noErr {
            UnregisterEventHotKey(registration)
            setRegistrationError(nil, for: action)
        } else {
            NSLog("SHAFT Co-work: hotkey %@ unavailable (%d)", action.rawValue, result)
            setRegistrationError(Self.systemConflictMessage, for: action)
        }
    }

    private func unregister(_ action: CoworkShortcutAction) {
        let wasDown = keysDown.remove(action) != nil
        if let entry = registrations.removeValue(forKey: action) {
            UnregisterEventHotKey(entry.ref)
        }
        // A key held down as it goes is let go; a latched request stays for the next tap (recording a shortcut must
        // not send it), and turning Co-work off ends it in the session.
        if wasDown, action == .hold { session.hold(false) }
    }

    private func setRegistrationError(_ message: String?, for action: CoworkShortcutAction) {
        session.shortcuts.setRegistrationError(message, for: action)
    }

    private func handle(_ action: CoworkShortcutAction, pressed: Bool) {
        if pressed {
            guard keysDown.insert(action).inserted else { return }
            let name: UXWord = switch action {
            case .toggle: "cowork_toggle"
            case .hold: "cowork_hold"
            case .send: "cowork_send"
            }
            UXLog.shared.record(.control, "shortcut", ["action": .word(name), "via": .word("key")])
        } else {
            guard keysDown.remove(action) != nil else { return }
        }
        switch action {
        case .toggle: if pressed { session.toggle() }
        case .hold: session.hold(pressed)
        case .send: if pressed { session.sendNow() }
        }
        updateCancelChords()
    }

    private static func hotKeyID(for action: CoworkShortcutAction) -> UInt32 {
        switch action {
        case .toggle: 1
        case .hold: 2
        case .send: 3
        }
    }

    private nonisolated static func action(for id: UInt32) -> CoworkShortcutAction? {
        switch id {
        case 1: .toggle
        case 2: .hold
        case 3: .send
        default: nil
        }
    }
}

private enum KeyboardLayoutNames {
    @MainActor
    static func keyName(for keyCode: UInt32) -> String? {
        guard !CoworkShortcut.isSpecialKey(keyCode), keyCode <= UInt32(UInt16.max) else { return nil }
        guard let source = TISCopyCurrentKeyboardLayoutInputSource()?.takeRetainedValue(),
              let data = layoutData(from: source) ?? asciiLayoutData(),
              let bytes = CFDataGetBytePtr(data) else {
            return nil
        }
        let layout = UnsafeRawPointer(bytes).assumingMemoryBound(to: UCKeyboardLayout.self)
        var deadKeyState: UInt32 = 0
        var chars = [UniChar](repeating: 0, count: 4)
        var length = 0
        let status = UCKeyTranslate(
            layout,
            UInt16(keyCode),
            UInt16(kUCKeyActionDisplay),
            0,
            UInt32(LMGetKbdType()),
            OptionBits(kUCKeyTranslateNoDeadKeysMask),
            &deadKeyState,
            chars.count,
            &length,
            &chars
        )
        guard status == noErr, length > 0 else { return nil }
        let raw = String(utf16CodeUnits: chars, count: length)
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty,
              trimmed.unicodeScalars.allSatisfy({ !CharacterSet.controlCharacters.contains($0) }) else {
            return nil
        }
        return trimmed.uppercased()
    }

    @MainActor
    private static func layoutData(from source: TISInputSource) -> CFData? {
        guard let raw = TISGetInputSourceProperty(source, kTISPropertyUnicodeKeyLayoutData) else { return nil }
        return Unmanaged<CFData>.fromOpaque(raw).takeUnretainedValue()
    }

    @MainActor
    private static func asciiLayoutData() -> CFData? {
        guard let source = TISCopyCurrentASCIICapableKeyboardLayoutInputSource()?.takeRetainedValue() else { return nil }
        return layoutData(from: source)
    }
}
