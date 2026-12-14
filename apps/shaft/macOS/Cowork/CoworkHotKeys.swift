import Carbon.HIToolbox
import Foundation
import Observation

/// Carbon delivers these events on the app's event loop, including the release when SHAFT is in the background.
@MainActor
final class CoworkHotKeys {
    private enum Key: UInt32 {
        case toggle = 1, hold, send
    }

    private nonisolated static let signature: OSType = "SHCW".utf8.reduce(0) { $0 << 8 | OSType($1) }
    static let toggleShortcut = "⌃⌥⌘C"
    static let holdShortcut = "⌥Space"
    static let sendShortcut = "⌥⏎"

    private let session: CoworkSession
    private var handler: EventHandlerRef?
    private var registrations: [Key: EventHotKeyRef] = [:]
    private var observing = false
    private var keysDown: Set<Key> = []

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
            guard status == noErr, id.signature == CoworkHotKeys.signature, let key = Key(rawValue: id.id) else {
                return OSStatus(eventNotHandledErr)
            }
            let pressed = GetEventKind(event) == UInt32(kEventHotKeyPressed)
            MainActor.assumeIsolated {
                Unmanaged<CoworkHotKeys>.fromOpaque(context).takeUnretainedValue().handle(key, pressed: pressed)
            }
            return noErr
        }, types.count, types, Unmanaged.passUnretained(self).toOpaque(), &handler)
        guard result == noErr else {
            NSLog("SHAFT Co-work: hotkey handler registration failed (%d)", result)
            return
        }
        register(.toggle, code: kVK_ANSI_C, modifiers: controlKey | optionKey | cmdKey)
        observing = true
        observe()
    }

    func stop() {
        observing = false
        for key in Array(registrations.keys) { unregister(key) }
        if let handler { RemoveEventHandler(handler) }
        handler = nil
    }

    private func observe() {
        guard observing else { return }
        withObservationTracking {
            if session.enabled {
                register(.hold, code: kVK_Space, modifiers: optionKey)
                if session.mode == .manual { register(.send, code: kVK_Return, modifiers: optionKey) }
                else { unregister(.send) }
            } else {
                unregister(.hold)
                unregister(.send)
            }
        } onChange: { [weak self] in
            Task { @MainActor in self?.observe() }
        }
    }

    private func register(_ key: Key, code: Int, modifiers: Int) {
        guard registrations[key] == nil else { return }
        var registration: EventHotKeyRef?
        let id = EventHotKeyID(signature: Self.signature, id: key.rawValue)
        let result = RegisterEventHotKey(UInt32(code), UInt32(modifiers), id, GetApplicationEventTarget(), 0, &registration)
        if let registration, result == noErr {
            registrations[key] = registration
        } else {
            NSLog("SHAFT Co-work: hotkey %u registration failed (%d)", key.rawValue, result)
        }
    }

    private func unregister(_ key: Key) {
        keysDown.remove(key)
        if let registration = registrations.removeValue(forKey: key) { UnregisterEventHotKey(registration) }
    }

    private func handle(_ key: Key, pressed: Bool) {
        if pressed {
            guard keysDown.insert(key).inserted else { return }
        } else {
            guard keysDown.remove(key) != nil else { return }
        }
        switch key {
        case .toggle: if pressed { session.toggle() }
        case .hold: session.hold(pressed)
        case .send: if pressed { session.sendNow() }
        }
    }
}
