import SHAFTKit
import SwiftUI
#if os(macOS)
import AppKit
#endif

// The apps' own Button, Toggle, Picker and Link. A type of this module hides SwiftUI's of the same name, so every
// control written in the apps is one of these, with nothing to remember at the call site: it draws SwiftUI's control
// and, while "Log everything" is on (Settings, General), records its use in the interaction log (docs/app-api.md,
// the interaction log) with its place in the source.
//
// What is recorded is the string catalog's key ("Delete %@?"), never the text shown: a name put into a title is an
// argument, which the key does not hold. A title made at run time (a `String`) records no title, only the place.

/// Recording a control's use.
@MainActor
enum UXControlLog {
    static func used<L: View>(_ name: UXWord, title key: LocalizedStringKey?, label: L,
                              at place: UXPlace, on: Bool? = nil) {
        guard UXLog.shared.isOn else { return }
        used(name, title: key.map { UXTitle($0) } ?? UXTitle(label: label), at: place, on: on)
    }

    static func used(_ name: UXWord, title: UXTitle?, at place: UXPlace, on: Bool? = nil) {
        let log = UXLog.shared
        guard log.isOn else { return }
        #if os(macOS)
        let via: UXWord = NSApp.currentEvent?.type == .keyDown ? "key" : "pointer"
        if let on {
            log.record(.control, name, title: title, at: place, ["via": .word(via), "on": .flag(on)])
        } else {
            log.record(.control, name, title: title, at: place, ["via": .word(via)])
        }
        #else
        if let on {
            log.record(.control, name, title: title, at: place, ["on": .flag(on)])
        } else {
            log.record(.control, name, title: title, at: place)
        }
        #endif
    }
}

extension UXTitle {
    /// The catalog key of a title written in the source: its format, without the arguments. SwiftUI has no public way to
    /// read it, so it is read by reflection; if a later SwiftUI names it otherwise there is no title, never a wrong one
    /// (UXControlsTests says so).
    init?(_ key: LocalizedStringKey) {
        guard let found = Mirror(reflecting: key).children.first(where: { $0.label == "key" })?.value as? String
        else { return nil }
        self.init(catalogKey: found)
    }

    /// Only follow SwiftUI's known storage path from a Text or a Label's Text title.
    init?<L: View>(label: L) {
        let text: Text
        if L.self == Text.self, let label = label as? Text {
            text = label
        } else if L.self == SwiftUI.Label<Text, Image>.self,
                  let title = Mirror(reflecting: label).descendant("title") as? Text {
            text = title
        } else {
            return nil
        }

        guard let storage = Mirror(reflecting: text).descendant("storage", "anyTextStorage"),
              String(describing: type(of: storage)) == "LocalizedTextStorage",
              let key = Mirror(reflecting: storage).descendant("key") as? LocalizedStringKey
        else { return nil }
        self.init(key)
    }
}

struct Button<L: View>: View {
    private let role: ButtonRole?
    private let title: LocalizedStringKey?
    private let place: UXPlace
    private let action: @MainActor () -> Void
    private let label: L

    var body: some View {
        SwiftUI.Button(role: role) {
            UXControlLog.used("button", title: title, label: label, at: place)
            action()
        } label: {
            label
        }
    }

    init(role: ButtonRole? = nil, action: @escaping @MainActor () -> Void, @ViewBuilder label: () -> L,
         file: StaticString = #fileID, line: UInt = #line, function: StaticString = #function) {
        self.init(role: role, title: nil, action: action, label: label(),
                  place: UXPlace(file: file, line: line, function: function))
    }

    private init(role: ButtonRole?, title: LocalizedStringKey?, action: @escaping @MainActor () -> Void, label: L,
                 place: UXPlace) {
        self.role = role
        self.title = title
        self.action = action
        self.label = label
        self.place = place
    }
}

extension Button where L == Text {
    init(_ title: LocalizedStringKey, role: ButtonRole? = nil, file: StaticString = #fileID, line: UInt = #line,
         function: StaticString = #function, action: @escaping @MainActor () -> Void) {
        self.init(role: role, title: title, action: action, label: Text(title),
                  place: UXPlace(file: file, line: line, function: function))
    }

    @_disfavoredOverload
    init(_ title: some StringProtocol, role: ButtonRole? = nil, file: StaticString = #fileID, line: UInt = #line,
         function: StaticString = #function, action: @escaping @MainActor () -> Void) {
        self.init(role: role, title: nil, action: action, label: Text(title),
                  place: UXPlace(file: file, line: line, function: function))
    }
}

extension Button where L == SwiftUI.Label<Text, Image> {
    init(_ title: LocalizedStringKey, systemImage: String, role: ButtonRole? = nil, file: StaticString = #fileID,
         line: UInt = #line, function: StaticString = #function, action: @escaping @MainActor () -> Void) {
        self.init(role: role, title: title, action: action, label: Label(title, systemImage: systemImage),
                  place: UXPlace(file: file, line: line, function: function))
    }

    @_disfavoredOverload
    init(_ title: some StringProtocol, systemImage: String, role: ButtonRole? = nil, file: StaticString = #fileID,
         line: UInt = #line, function: StaticString = #function, action: @escaping @MainActor () -> Void) {
        self.init(role: role, title: nil, action: action, label: Label(title, systemImage: systemImage),
                  place: UXPlace(file: file, line: line, function: function))
    }
}

extension Binding {
    /// The same binding, telling `used` each value a control sets.
    @MainActor
    fileprivate func recording(_ used: @escaping @MainActor (Value) -> Void) -> Binding<Value> {
        Binding(get: { wrappedValue }, set: { value, transaction in
            used(value)
            self.transaction(transaction).wrappedValue = value
        })
    }
}

struct Toggle<L: View>: View {
    private let title: LocalizedStringKey?
    private let place: UXPlace
    private let isOn: Binding<Bool>
    private let label: L

    var body: some View {
        SwiftUI.Toggle(isOn: isOn.recording { on in
            UXControlLog.used("toggle", title: title, label: label, at: place, on: on)
        }) { label }
    }

    init(isOn: Binding<Bool>, @ViewBuilder label: () -> L, file: StaticString = #fileID, line: UInt = #line,
         function: StaticString = #function) {
        self.init(title: nil, isOn: isOn, label: label(), place: UXPlace(file: file, line: line, function: function))
    }

    private init(title: LocalizedStringKey?, isOn: Binding<Bool>, label: L, place: UXPlace) {
        self.title = title
        self.isOn = isOn
        self.label = label
        self.place = place
    }
}

extension Toggle where L == Text {
    init(_ title: LocalizedStringKey, isOn: Binding<Bool>, file: StaticString = #fileID, line: UInt = #line,
         function: StaticString = #function) {
        self.init(title: title, isOn: isOn, label: Text(title),
                  place: UXPlace(file: file, line: line, function: function))
    }

    @_disfavoredOverload
    init(_ title: some StringProtocol, isOn: Binding<Bool>, file: StaticString = #fileID, line: UInt = #line,
         function: StaticString = #function) {
        self.init(title: nil, isOn: isOn, label: Text(title),
                  place: UXPlace(file: file, line: line, function: function))
    }
}

/// The value picked is never recorded: it may be an instance, a calendar or a model.
struct Picker<L: View, Selection: Hashable, Content: View>: View {
    private let title: LocalizedStringKey?
    private let place: UXPlace
    private let selection: Binding<Selection>
    private let content: Content
    private let label: L

    var body: some View {
        SwiftUI.Picker(selection: selection.recording { _ in
            UXControlLog.used("picker", title: title, label: label, at: place)
        }) { content } label: { label }
    }

    init(selection: Binding<Selection>, @ViewBuilder content: () -> Content, @ViewBuilder label: () -> L,
         file: StaticString = #fileID, line: UInt = #line, function: StaticString = #function) {
        self.init(title: nil, selection: selection, content: content(), label: label(),
                  place: UXPlace(file: file, line: line, function: function))
    }

    private init(title: LocalizedStringKey?, selection: Binding<Selection>, content: Content, label: L,
                 place: UXPlace) {
        self.title = title
        self.selection = selection
        self.content = content
        self.label = label
        self.place = place
    }
}

extension Picker where L == Text {
    init(_ title: LocalizedStringKey, selection: Binding<Selection>, file: StaticString = #fileID,
         line: UInt = #line, function: StaticString = #function, @ViewBuilder content: () -> Content) {
        self.init(title: title, selection: selection, content: content(), label: Text(title),
                  place: UXPlace(file: file, line: line, function: function))
    }

    @_disfavoredOverload
    init(_ title: some StringProtocol, selection: Binding<Selection>, file: StaticString = #fileID,
         line: UInt = #line, function: StaticString = #function, @ViewBuilder content: () -> Content) {
        self.init(title: nil, selection: selection, content: content(), label: Text(title),
                  place: UXPlace(file: file, line: line, function: function))
    }
}

/// The address is never recorded.
struct Link<L: View>: View {
    private let title: LocalizedStringKey?
    private let place: UXPlace
    private let destination: URL
    private let label: L
    @Environment(\.openURL) private var openURL

    var body: some View {
        SwiftUI.Link(destination: destination) { label }
            .environment(\.openURL, OpenURLAction { [openURL] url in
                UXControlLog.used("link", title: title, label: label, at: place)
                openURL(url)
                return .handled
            })
    }

    init(destination: URL, @ViewBuilder label: () -> L, file: StaticString = #fileID, line: UInt = #line,
         function: StaticString = #function) {
        self.init(title: nil, destination: destination, label: label(),
                  place: UXPlace(file: file, line: line, function: function))
    }

    private init(title: LocalizedStringKey?, destination: URL, label: L, place: UXPlace) {
        self.title = title
        self.destination = destination
        self.label = label
        self.place = place
    }
}

extension Link where L == Text {
    init(_ title: LocalizedStringKey, destination: URL, file: StaticString = #fileID, line: UInt = #line,
         function: StaticString = #function) {
        self.init(title: title, destination: destination, label: Text(title),
                  place: UXPlace(file: file, line: line, function: function))
    }
}

extension Binding {
    /// Apply only to the binding handed to the list or navigation stack, so changes by the app go straight to state.
    @MainActor
    func uxRows(_ list: UXWord, file: StaticString = #fileID, line: UInt = #line, function: StaticString = #function,
                when chosen: @escaping (Value, Value) -> Bool) -> Binding<Value> {
        recording { value in
            if chosen(wrappedValue, value) {
                UXLog.shared.record(.control, "row", at: UXPlace(file: file, line: line, function: function),
                                    ["list": .word(list)])
            }
        }
    }

    @MainActor
    func uxDisclosure(file: StaticString = #fileID, line: UInt = #line, function: StaticString = #function) -> Self
    where Value == Bool {
        recording { expanded in
            if wrappedValue != expanded {
                UXLog.shared.record(.control, "disclosure", at: UXPlace(file: file, line: line, function: function),
                                    ["on": .flag(expanded)])
            }
        }
    }
}

/// A disclosure group whose expansion state belongs to the group.
struct UXDisclosure<Content: View, Label: View>: View {
    @State private var expanded = false
    private let content: Content
    private let label: Label
    private let file: StaticString
    private let line: UInt
    private let function: StaticString

    init(file: StaticString = #fileID, line: UInt = #line, function: StaticString = #function,
         @ViewBuilder content: () -> Content, @ViewBuilder label: () -> Label) {
        self.file = file
        self.line = line
        self.function = function
        self.content = content()
        self.label = label()
    }

    var body: some View {
        DisclosureGroup(isExpanded: $expanded.uxDisclosure(file: file, line: line, function: function)) {
            content
        } label: {
            label
        }
    }
}

extension View {
    func uxSearchable(text: Binding<String>, placement: SearchFieldPlacement = .automatic, prompt: Text,
                      file: StaticString = #fileID, line: UInt = #line, function: StaticString = #function) -> some View {
        modifier(UXSearch(text: text, placement: placement, prompt: prompt,
                          place: UXPlace(file: file, line: line, function: function)))
    }
}

/// A search is recorded once, as its field gets its first character: never what is searched for.
private struct UXSearch: ViewModifier {
    @Binding var text: String
    let placement: SearchFieldPlacement
    let prompt: Text
    let place: UXPlace

    func body(content: Content) -> some View {
        content.searchable(text: $text.recording { value in
            if text.isEmpty, !value.isEmpty { UXLog.shared.record(.compose, "search", at: place) }
        }, placement: placement, prompt: prompt)
    }
}
