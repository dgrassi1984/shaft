import Foundation
import Testing
@testable import SHAFTKit

struct CoworkShortcutTests {
    @Test func symbolicHotKeyMatchesOnlyEnabledExactChord() {
        let shortcut = CoworkShortcut.defaultHold
        #expect(shortcut.matchesSymbolicHotKey(keyCode: 0x31, modifiers: CoworkShortcut.option, enabled: true))
        #expect(!shortcut.matchesSymbolicHotKey(keyCode: 0x31, modifiers: CoworkShortcut.option, enabled: false))
        #expect(!shortcut.matchesSymbolicHotKey(keyCode: 0x30, modifiers: CoworkShortcut.option, enabled: true))
        #expect(!shortcut.matchesSymbolicHotKey(keyCode: 0x31, modifiers: CoworkShortcut.option | CoworkShortcut.shift, enabled: true))
        #expect(shortcut.matchesSymbolicHotKey(keyCode: 0x31, modifiers: CoworkShortcut.option | (1 << 10), enabled: true))
    }

    @Test func symbolicHotKeyConflictsIgnoreObsoleteDashboardAndExplicitFnChords() {
        let dashboard = [
            CoworkSymbolicHotKey(keyCode: 111, modifiers: 0x20000, enabled: true),
            CoworkSymbolicHotKey(keyCode: 111, modifiers: 0x20200, enabled: true),
        ]
        let f12 = CoworkShortcut(keyCode: 111, modifiers: 0)
        let shiftF12 = CoworkShortcut(keyCode: 111, modifiers: CoworkShortcut.shift)
        #expect(!f12.isUsedByMacOS(symbolicHotKeys: dashboard))
        #expect(!shiftF12.isUsedByMacOS(symbolicHotKeys: dashboard))
        #expect(f12.isUsedByMacOS(symbolicHotKeys: dashboard + [dashboard[0]]))
        #expect(shiftF12.isUsedByMacOS(symbolicHotKeys: dashboard + [dashboard[1]]))
        #expect(!f12.isUsedByMacOS(symbolicHotKeys: dashboard + [
            CoworkSymbolicHotKey(keyCode: 111, modifiers: 0x20000, enabled: false),
        ]))

        let f11 = CoworkShortcut(keyCode: 103, modifiers: 0)
        #expect(f11.isUsedByMacOS(symbolicHotKeys: [
            CoworkSymbolicHotKey(keyCode: 103, modifiers: 0x20000, enabled: true),
        ]))
        let controlF = CoworkShortcut(keyCode: 3, modifiers: CoworkShortcut.control)
        #expect(!controlF.isUsedByMacOS(symbolicHotKeys: [
            CoworkSymbolicHotKey(keyCode: 3, modifiers: 0x21000, enabled: true),
        ]))
        #expect(controlF.isUsedByMacOS(symbolicHotKeys: [
            CoworkSymbolicHotKey(keyCode: 3, modifiers: 0x1000, enabled: true),
        ]))
        let commandBackslash = CoworkShortcut(keyCode: 42, modifiers: CoworkShortcut.command)
        #expect(!commandBackslash.isUsedByMacOS(symbolicHotKeys: [
            CoworkSymbolicHotKey(keyCode: 42, modifiers: 0x20100, enabled: true),
        ]))
        let controlLeft = CoworkShortcut(keyCode: 123, modifiers: CoworkShortcut.control)
        #expect(controlLeft.isUsedByMacOS(symbolicHotKeys: [
            CoworkSymbolicHotKey(keyCode: 123, modifiers: 0x21000, enabled: true),
        ]))
        let optionF12 = CoworkShortcut(keyCode: 111, modifiers: CoworkShortcut.option)
        #expect(optionF12.isUsedByMacOS(symbolicHotKeys: dashboard + [
            CoworkSymbolicHotKey(keyCode: 111, modifiers: 0x20800, enabled: true),
        ]))
    }

    @Test func defaultsMatchHistoricalBindingsAndDisplayStrings() {
        #expect(CoworkShortcut.defaultToggle == CoworkShortcut(keyCode: 0x08, modifiers: CoworkShortcut.control | CoworkShortcut.option | CoworkShortcut.command))
        #expect(CoworkShortcut.defaultToggle.displayString == "⌃⌥⌘C")
        #expect(CoworkShortcut.defaultHold == CoworkShortcut(keyCode: 0x31, modifiers: CoworkShortcut.option))
        #expect(CoworkShortcut.defaultHold.displayString == "⌥Space")
        #expect(CoworkShortcut.defaultSend == CoworkShortcut(keyCode: 0x24, modifiers: CoworkShortcut.option))
        #expect(CoworkShortcut.defaultSend.displayString == "⌥⏎")
        #expect(CoworkShortcutSet.defaults.isDefault)
    }

    @Test func cancelChordsFollowTalkModifiersWithoutConflicting() {
        let bare = CoworkShortcut(keyCode: CoworkShortcut.escapeKeyCode, modifiers: 0)
        let option = CoworkShortcut(keyCode: CoworkShortcut.escapeKeyCode, modifiers: CoworkShortcut.option)
        #expect(CoworkShortcutSet.defaults.cancelChords == [bare, option])

        var set = CoworkShortcutSet.defaults
        for action in CoworkShortcutAction.allCases {
            var conflicting = set
            #expect(conflicting.set(option, for: action) == nil)
            #expect(conflicting.cancelChords == [bare])
        }
        set.hold = CoworkShortcut(keyCode: 0x7A, modifiers: 0)
        #expect(set.cancelChords == [bare])
        set.hold = CoworkShortcut(keyCode: 0x7A, modifiers: CoworkShortcut.command | CoworkShortcut.shift)
        #expect(set.cancelChords == [bare, CoworkShortcut(keyCode: CoworkShortcut.escapeKeyCode,
                                                        modifiers: CoworkShortcut.command | CoworkShortcut.shift)])
    }

    @Test func displayStringUsesCanonicalModifierOrderAndKeyTable() {
        let allMods = CoworkShortcut.command | CoworkShortcut.shift | CoworkShortcut.option | CoworkShortcut.control
        #expect(CoworkShortcut(keyCode: 0x00, modifiers: allMods).displayString == "⌃⌥⇧⌘A")
        #expect(CoworkShortcut(keyCode: 0x1D, modifiers: CoworkShortcut.command).displayString == "⌘0")
        #expect(CoworkShortcut(keyCode: 0x17, modifiers: CoworkShortcut.control | CoworkShortcut.shift).displayString == "⌃⇧5")
        #expect(CoworkShortcut(keyCode: 0x31, modifiers: CoworkShortcut.option).displayString == "⌥Space")
        #expect(CoworkShortcut(keyCode: 0x24, modifiers: CoworkShortcut.option).displayString == "⌥⏎")
        #expect(CoworkShortcut(keyCode: 0x30, modifiers: CoworkShortcut.control).displayString == "⌃Tab")
        #expect(CoworkShortcut(keyCode: 0x35, modifiers: CoworkShortcut.option).displayString == "⌥Esc")
        #expect(CoworkShortcut(keyCode: 0x7B, modifiers: CoworkShortcut.option).displayString == "⌥←")
        #expect(CoworkShortcut(keyCode: 0x7C, modifiers: CoworkShortcut.option).displayString == "⌥→")
        #expect(CoworkShortcut(keyCode: 0x7D, modifiers: CoworkShortcut.option).displayString == "⌥↓")
        #expect(CoworkShortcut(keyCode: 0x7E, modifiers: CoworkShortcut.option).displayString == "⌥↑")
        #expect(CoworkShortcut(keyCode: 0x1B, modifiers: CoworkShortcut.command).displayString == "⌘-")
        #expect(CoworkShortcut(keyCode: 0x2C, modifiers: CoworkShortcut.command).displayString == "⌘/")
        #expect(CoworkShortcut(keyCode: 0x32, modifiers: CoworkShortcut.option).displayString == "⌥`")
        #expect(CoworkShortcut(keyCode: 0x7A, modifiers: 0).displayString == "F1")
        #expect(CoworkShortcut(keyCode: 0x6F, modifiers: 0).displayString == "F12")
        #expect(CoworkShortcut(keyCode: 0x5A, modifiers: 0).displayString == "F20")
        #expect(CoworkShortcut(keyCode: 0xFF, modifiers: CoworkShortcut.command).displayString == "⌘Key 255")
    }

    @Test func layoutResolverOverridesPrintableKeysButKeepsSpecialKeys() {
        let bracket = CoworkShortcut(keyCode: 0x21, modifiers: CoworkShortcut.option)
        #expect(bracket.displayString(keyName: { $0 == 0x21 ? "È" : nil }) == "⌥È")
        let space = CoworkShortcut(keyCode: 0x31, modifiers: CoworkShortcut.option)
        #expect(space.displayString(keyName: { _ in " " }) == "⌥Space")
        let f5 = CoworkShortcut(keyCode: 0x60, modifiers: 0)
        #expect(f5.displayString(keyName: { _ in "X" }) == "F5")
    }

    @Test func codableRoundTripsAndMasksUnsupportedModifierBits() throws {
        let strayBits = CoworkShortcut.option | CoworkShortcut.command | (1 << 16) | (1 << 10)
        let original = CoworkShortcut(keyCode: 0x08, modifiers: strayBits)
        #expect(original.modifiers == (CoworkShortcut.option | CoworkShortcut.command))
        let data = try JSONEncoder().encode(original)
        let decoded = try JSONDecoder().decode(CoworkShortcut.self, from: data)
        #expect(decoded == original)

        let raw = Data(#"{"keyCode":8,"modifiers":\#(strayBits)}"#.utf8)
        let decodedRaw = try JSONDecoder().decode(CoworkShortcut.self, from: raw)
        #expect(decodedRaw == original)
    }

    @Test func validationRequiresPrimaryModifierExceptForFunctionKeys() {
        // Plain keys and Shift-only combos are rejected.
        #expect(CoworkShortcut(keyCode: 0x08, modifiers: 0).validationError == .missingModifier)
        #expect(CoworkShortcut(keyCode: 0x08, modifiers: CoworkShortcut.shift).validationError == .missingModifier)
        #expect(CoworkShortcut(keyCode: 0x31, modifiers: CoworkShortcut.shift).validationError == .missingModifier)
        #expect(CoworkShortcut(keyCode: 0x35, modifiers: 0).validationError == .missingModifier)
        #expect(!CoworkShortcut(keyCode: 0x08, modifiers: CoworkShortcut.shift).isValid)

        // Modifier-only key codes are rejected even if modifier bits are set.
        for code: UInt32 in [0x36, 0x37, 0x38, 0x39, 0x3A, 0x3B, 0x3C, 0x3D, 0x3E, 0x3F] {
            #expect(CoworkShortcut(keyCode: code, modifiers: CoworkShortcut.command).validationError == .modifierOnly)
        }

        // Control, Option, or Command (with or without Shift) are accepted.
        #expect(CoworkShortcut(keyCode: 0x08, modifiers: CoworkShortcut.control).isValid)
        #expect(CoworkShortcut(keyCode: 0x08, modifiers: CoworkShortcut.option).isValid)
        #expect(CoworkShortcut(keyCode: 0x08, modifiers: CoworkShortcut.command).isValid)
        #expect(CoworkShortcut(keyCode: 0x08, modifiers: CoworkShortcut.command | CoworkShortcut.shift).isValid)

        // All F1–F20 keys are valid bare or with Shift only.
        let fKeys: [UInt32] = [0x7A, 0x78, 0x63, 0x76, 0x60, 0x61, 0x62, 0x64, 0x65, 0x6D,
                               0x67, 0x6F, 0x69, 0x6B, 0x71, 0x6A, 0x40, 0x4F, 0x50, 0x5A]
        for code in fKeys {
            #expect(CoworkShortcut(keyCode: code, modifiers: 0).isValid)
            #expect(CoworkShortcut(keyCode: code, modifiers: CoworkShortcut.shift).isValid)
        }
    }

    @Test func conflictCheckRefusesDuplicateBindingsAcrossActions() {
        var set = CoworkShortcutSet.defaults
        // Same combo as another action is refused without mutating.
        #expect(set.set(.defaultToggle, for: .hold) == .conflict(.toggle))
        #expect(set.hold == .defaultHold)
        #expect(set.set(.defaultHold, for: .send) == .conflict(.hold))
        #expect(set.send == .defaultSend)
        #expect(set.set(.defaultSend, for: .toggle) == .conflict(.send))
        #expect(set.toggle == .defaultToggle)

        // Re-assigning the same action to its own current shortcut succeeds.
        #expect(set.set(.defaultToggle, for: .toggle) == nil)

        // Changing toggle frees its old shortcut so hold can take it.
        let f18 = CoworkShortcut(keyCode: 0x4F, modifiers: 0)
        #expect(set.set(f18, for: .toggle) == nil)
        #expect(!set.isDefault)
        #expect(set.set(.defaultToggle, for: .hold) == nil)
        #expect(set.toggle == f18)
        #expect(set.hold == .defaultToggle)
    }

    @Test func userDefaultsPersistenceRoundTripsAndHandlesInvalidEntries() throws {
        let suite = "shaft-cowork-shortcuts-\(UUID().uuidString)"
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }

        #expect(CoworkShortcutSet.load(from: defaults) == .defaults)

        var custom = CoworkShortcutSet.defaults
        let f13 = CoworkShortcut(keyCode: 0x69, modifiers: 0)
        let optK = CoworkShortcut(keyCode: 0x28, modifiers: CoworkShortcut.option)
        let cmdEnter = CoworkShortcut(keyCode: 0x24, modifiers: CoworkShortcut.command)
        #expect(custom.set(f13, for: .toggle) == nil)
        #expect(custom.set(optK, for: .hold) == nil)
        #expect(custom.set(cmdEnter, for: .send) == nil)
        custom.save(to: defaults)

        #expect(defaults.data(forKey: "cowork.shortcut.toggle") != nil)
        #expect(defaults.data(forKey: "cowork.shortcut.hold") != nil)
        #expect(defaults.data(forKey: "cowork.shortcut.send") != nil)
        #expect(CoworkShortcutSet.load(from: defaults) == custom)

        // Corrupt JSON or invalid shortcut falls back to default for that action.
        defaults.set(Data("not json".utf8), forKey: CoworkShortcutAction.toggle.defaultsKey)
        CoworkShortcutSet.save(CoworkShortcut(keyCode: 0x00, modifiers: 0), for: .hold, to: defaults)
        let recovered = CoworkShortcutSet.load(from: defaults)
        #expect(recovered.toggle == .defaultToggle)
        #expect(recovered.hold == .defaultHold)
        #expect(recovered.send == cmdEnter)

        // Duplicate entries written externally are deduplicated on load.
        CoworkShortcutSet.save(cmdEnter, for: .toggle, to: defaults)
        CoworkShortcutSet.save(cmdEnter, for: .hold, to: defaults)
        CoworkShortcutSet.save(cmdEnter, for: .send, to: defaults)
        let deduped = CoworkShortcutSet.load(from: defaults)
        #expect(Set([deduped.toggle, deduped.hold, deduped.send]).count == 3)

        // Clear restores defaults.
        CoworkShortcutSet.clear(in: defaults)
        #expect(CoworkShortcutSet.load(from: defaults) == .defaults)
    }
}
