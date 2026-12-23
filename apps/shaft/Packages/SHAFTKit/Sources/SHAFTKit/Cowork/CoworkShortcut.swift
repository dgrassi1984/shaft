import Foundation

/// A global Co-work keyboard shortcut stored as a Carbon virtual key code and modifier mask.
public struct CoworkShortcut: Codable, Equatable, Hashable, Sendable {
    // Carbon HIToolbox modifier bitmasks (Events.h).
    public static let command: UInt32 = 1 << 8
    public static let shift: UInt32 = 1 << 9
    public static let option: UInt32 = 1 << 11
    public static let control: UInt32 = 1 << 12
    public static let allModifiers: UInt32 = control | option | shift | command
    public static let primaryModifiers: UInt32 = control | option | command

    // Carbon virtual key codes used by defaults and recording (Events.h).
    public static let escapeKeyCode: UInt32 = 0x35

    public static let defaultToggle = CoworkShortcut(keyCode: 0x08, modifiers: control | option | command) // ⌃⌥⌘C
    public static let defaultHold = CoworkShortcut(keyCode: 0x31, modifiers: option)                       // ⌥Space
    public static let defaultSend = CoworkShortcut(keyCode: 0x24, modifiers: option)                       // ⌥⏎

    public let keyCode: UInt32
    public let modifiers: UInt32

    public init(keyCode: UInt32, modifiers: UInt32) {
        self.keyCode = keyCode
        self.modifiers = modifiers & Self.allModifiers
    }

    public init(from decoder: any Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        let keyCode = try container.decode(UInt32.self, forKey: .keyCode)
        let modifiers = try container.decode(UInt32.self, forKey: .modifiers)
        self.init(keyCode: keyCode, modifiers: modifiers)
    }

    public func matchesSymbolicHotKey(keyCode: UInt32, modifiers: UInt32, enabled: Bool) -> Bool {
        // Function and navigation keys carry the fn bit even when fn is not held.
        if (modifiers & (1 << 17)) != 0 && !Self.keysWithImplicitFn.contains(keyCode) { return false }
        return enabled && self == CoworkShortcut(keyCode: keyCode, modifiers: modifiers)
    }

    public func isUsedByMacOS(symbolicHotKeys: [CoworkSymbolicHotKey]) -> Bool {
        let matches = symbolicHotKeys.filter {
            matchesSymbolicHotKey(keyCode: $0.keyCode, modifiers: $0.modifiers, enabled: $0.enabled)
        }.count
        // macOS still lists the removed Dashboard's F12 and Shift-F12 shortcuts without their symbolic IDs.
        // Discount one enabled match for each of those chords.
        if keyCode == 0x6F && (modifiers == 0 || modifiers == Self.shift) { return matches > 1 }
        return matches > 0
    }

    public var isFunctionKey: Bool { Self.functionKeyCodes.contains(keyCode) }
    public var isModifierKey: Bool { Self.modifierKeyCodes.contains(keyCode) }

    /// A valid shortcut is not a bare modifier key, and requires at least one of ⌃⌥⌘ unless it is an F-key.
    public var validationError: CoworkShortcutValidationError? {
        if isModifierKey { return .modifierOnly }
        if !isFunctionKey && (modifiers & Self.primaryModifiers) == 0 { return .missingModifier }
        return nil
    }

    public var isValid: Bool { validationError == nil }

    /// Modifier glyphs in standard macOS order (⌃⌥⇧⌘).
    public var modifierSymbols: String {
        var result = ""
        if (modifiers & Self.control) != 0 { result.append("⌃") }
        if (modifiers & Self.option) != 0 { result.append("⌥") }
        if (modifiers & Self.shift) != 0 { result.append("⇧") }
        if (modifiers & Self.command) != 0 { result.append("⌘") }
        return result
    }

    /// Display string using the built-in US ANSI key table (no system calls).
    public var displayString: String { displayString(keyName: { _ in nil }) }

    /// Display string, optionally resolving printable key names against the active keyboard layout.
    public func displayString(keyName: (UInt32) -> String?) -> String {
        let key: String
        if let special = Self.specialKeyNames[keyCode] {
            key = special
        } else if let resolved = keyName(keyCode), !resolved.isEmpty {
            key = resolved
        } else if let ansi = Self.ansiKeyNames[keyCode] {
            key = ansi
        } else {
            key = "Key \(keyCode)"
        }
        return modifierSymbols + key
    }

    public static func isSpecialKey(_ keyCode: UInt32) -> Bool {
        specialKeyNames[keyCode] != nil
    }

    private static let modifierKeyCodes: Set<UInt32> = [
        0x36, // RightCommand
        0x37, // Command
        0x38, // Shift
        0x39, // CapsLock
        0x3A, // Option
        0x3B, // Control
        0x3C, // RightShift
        0x3D, // RightOption
        0x3E, // RightControl
        0x3F, // Function
    ]

    private static let functionKeyCodes: Set<UInt32> = [
        0x7A, 0x78, 0x63, 0x76, 0x60, 0x61, 0x62, 0x64, 0x65, 0x6D,
        0x67, 0x6F, 0x69, 0x6B, 0x71, 0x6A, 0x40, 0x4F, 0x50, 0x5A,
    ]

    private static let keysWithImplicitFn = functionKeyCodes.union([
        0x7B, 0x7C, 0x7D, 0x7E, // Arrows
        0x73, 0x77, 0x74, 0x79, // Home, End, PageUp, PageDown
        0x75, 0x72,             // Forward Delete, Help
    ])

    /// Layout-independent key names (control keys, arrows, F1–F20, keypad).
    private static let specialKeyNames: [UInt32: String] = [
        0x24: "⏎",
        0x30: "Tab",
        0x31: "Space",
        0x33: "⌫",
        0x35: "Esc",
        0x4C: "⌤",
        0x73: "Home",
        0x74: "PageUp",
        0x75: "⌦",
        0x77: "End",
        0x79: "PageDown",
        0x7B: "←",
        0x7C: "→",
        0x7D: "↓",
        0x7E: "↑",
        0x7A: "F1",
        0x78: "F2",
        0x63: "F3",
        0x76: "F4",
        0x60: "F5",
        0x61: "F6",
        0x62: "F7",
        0x64: "F8",
        0x65: "F9",
        0x6D: "F10",
        0x67: "F11",
        0x6F: "F12",
        0x69: "F13",
        0x6B: "F14",
        0x71: "F15",
        0x6A: "F16",
        0x40: "F17",
        0x4F: "F18",
        0x50: "F19",
        0x5A: "F20",
        0x41: "KP.",
        0x43: "KP*",
        0x45: "KP+",
        0x47: "Clear",
        0x4B: "KP/",
        0x4E: "KP-",
        0x51: "KP=",
        0x52: "KP0",
        0x53: "KP1",
        0x54: "KP2",
        0x55: "KP3",
        0x56: "KP4",
        0x57: "KP5",
        0x58: "KP6",
        0x59: "KP7",
        0x5B: "KP8",
        0x5C: "KP9",
    ]

    /// Fallback US ANSI keycap names for letters, digits and punctuation.
    private static let ansiKeyNames: [UInt32: String] = [
        0x00: "A", 0x01: "S", 0x02: "D", 0x03: "F", 0x04: "H", 0x05: "G",
        0x06: "Z", 0x07: "X", 0x08: "C", 0x09: "V", 0x0A: "§", 0x0B: "B",
        0x0C: "Q", 0x0D: "W", 0x0E: "E", 0x0F: "R", 0x10: "Y", 0x11: "T",
        0x12: "1", 0x13: "2", 0x14: "3", 0x15: "4", 0x16: "6", 0x17: "5",
        0x18: "=", 0x19: "9", 0x1A: "7", 0x1B: "-", 0x1C: "8", 0x1D: "0",
        0x1E: "]", 0x1F: "O", 0x20: "U", 0x21: "[", 0x22: "I", 0x23: "P",
        0x25: "L", 0x26: "J", 0x27: "'", 0x28: "K", 0x29: ";", 0x2A: "\\",
        0x2B: ",", 0x2C: "/", 0x2D: "N", 0x2E: "M", 0x2F: ".", 0x32: "`",
    ]
}

public struct CoworkSymbolicHotKey: Sendable {
    public let keyCode: UInt32
    public let modifiers: UInt32
    public let enabled: Bool

    public init(keyCode: UInt32, modifiers: UInt32, enabled: Bool) {
        self.keyCode = keyCode
        self.modifiers = modifiers
        self.enabled = enabled
    }
}

public enum CoworkShortcutAction: String, CaseIterable, Codable, Hashable, Sendable, Identifiable {
    case toggle
    case hold
    case send

    public var id: String { rawValue }

    public var title: String {
        switch self {
        case .toggle: "Toggle Co-work"
        case .hold: "Talk (hold, or tap twice)"
        case .send: "Send Now in Manual Mode"
        }
    }

    public var defaultsKey: String { "cowork.shortcut.\(rawValue)" }

    public var defaultShortcut: CoworkShortcut {
        switch self {
        case .toggle: .defaultToggle
        case .hold: .defaultHold
        case .send: .defaultSend
        }
    }
}

public enum CoworkShortcutValidationError: Equatable, Error, Sendable {
    case modifierOnly
    case missingModifier
    case conflict(CoworkShortcutAction)

    public var message: String {
        switch self {
        case .modifierOnly:
            "Press a key with the modifiers."
        case .missingModifier:
            "Include ⌃, ⌥ or ⌘ (or use an F-key)."
        case .conflict(let action):
            "Already used by \(action.title)."
        }
    }
}

/// The three remappable Co-work shortcuts, with validation, conflict checking and UserDefaults persistence.
public struct CoworkShortcutSet: Equatable, Codable, Sendable {
    public var toggle: CoworkShortcut
    public var hold: CoworkShortcut
    public var send: CoworkShortcut

    public static let defaults = CoworkShortcutSet(
        toggle: .defaultToggle,
        hold: .defaultHold,
        send: .defaultSend
    )

    public init(toggle: CoworkShortcut = .defaultToggle,
                hold: CoworkShortcut = .defaultHold,
                send: CoworkShortcut = .defaultSend) {
        self.toggle = toggle
        self.hold = hold
        self.send = send
    }

    public var isDefault: Bool { self == .defaults }

    public var cancelChords: [CoworkShortcut] {
        let bare = CoworkShortcut(keyCode: CoworkShortcut.escapeKeyCode, modifiers: 0)
        let modified = CoworkShortcut(keyCode: CoworkShortcut.escapeKeyCode, modifiers: hold.modifiers)
        let candidates = bare == modified ? [bare] : [bare, modified]
        return candidates.filter { $0 != toggle && $0 != hold && $0 != send }
    }

    public subscript(_ action: CoworkShortcutAction) -> CoworkShortcut {
        get {
            switch action {
            case .toggle: toggle
            case .hold: hold
            case .send: send
            }
        }
        set {
            switch action {
            case .toggle: toggle = newValue
            case .hold: hold = newValue
            case .send: send = newValue
            }
        }
    }

    public func validate(_ shortcut: CoworkShortcut, for action: CoworkShortcutAction) -> CoworkShortcutValidationError? {
        if let error = shortcut.validationError { return error }
        for other in CoworkShortcutAction.allCases where other != action {
            if self[other] == shortcut { return .conflict(other) }
        }
        return nil
    }

    @discardableResult
    public mutating func set(_ shortcut: CoworkShortcut, for action: CoworkShortcutAction) -> CoworkShortcutValidationError? {
        if let error = validate(shortcut, for: action) { return error }
        self[action] = shortcut
        return nil
    }

    public static func load(from defaults: UserDefaults = .standard) -> CoworkShortcutSet {
        let decoder = JSONDecoder()
        var loaded: [CoworkShortcutAction: CoworkShortcut] = [:]
        for action in CoworkShortcutAction.allCases {
            if let data = defaults.data(forKey: action.defaultsKey),
               let shortcut = try? decoder.decode(CoworkShortcut.self, from: data),
               shortcut.isValid {
                loaded[action] = shortcut
            } else {
                loaded[action] = action.defaultShortcut
            }
        }
        // Guarantee no duplicate bindings even if defaults were edited externally.
        var used: Set<CoworkShortcut> = []
        var result = CoworkShortcutSet.defaults
        for action in CoworkShortcutAction.allCases {
            if let candidate = loaded[action], used.insert(candidate).inserted {
                result[action] = candidate
            } else if used.insert(action.defaultShortcut).inserted {
                result[action] = action.defaultShortcut
            } else {
                return .defaults
            }
        }
        return result
    }

    public func save(to defaults: UserDefaults = .standard) {
        for action in CoworkShortcutAction.allCases {
            Self.save(self[action], for: action, to: defaults)
        }
    }

    public static func save(_ shortcut: CoworkShortcut, for action: CoworkShortcutAction,
                            to defaults: UserDefaults = .standard) {
        if let data = try? JSONEncoder().encode(shortcut) {
            defaults.set(data, forKey: action.defaultsKey)
        }
    }

    public static func clear(in defaults: UserDefaults = .standard) {
        for action in CoworkShortcutAction.allCases {
            defaults.removeObject(forKey: action.defaultsKey)
        }
    }
}
