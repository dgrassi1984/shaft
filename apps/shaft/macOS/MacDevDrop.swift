#if DEBUG
import AppKit

/// A file dragged in from Finder, for the Mac dev driver (`dropfile`): the view AppKit would pick takes the same calls
/// in the same order, with no pointer moved and no window brought forward.
@MainActor
enum MacDevDrop {
    /// `asImage`: the picture's bytes and its web address, as a browser drags one, instead of the file.
    static func drop(_ file: URL, asImage: Bool = false, at point: NSPoint, in window: NSWindow, log: (String) -> Void) async {
        let board = NSPasteboard(name: .drag)             // where a drag puts what it carries; not the clipboard
        board.clearContents()
        if asImage {
            guard let data = try? Data(contentsOf: file) else { return log("no picture at \(file.path)") }
            board.declareTypes([.png, .URL, .string], owner: nil)
            board.setData(data, forType: .png)
            board.setString("https://example.com/\(file.lastPathComponent)", forType: .URL)
            board.setString("https://example.com/\(file.lastPathComponent)", forType: .string)
        } else {
            board.writeObjects([file as NSURL])
        }
        guard let root = window.contentView?.superview else { return log("no window") }
        let found = destinations(in: root, at: point)
        log("drop at \(Int(point.x)),\(Int(point.y)) [\((board.types ?? []).map(\.rawValue).joined(separator: " "))]")
        for view in found {
            log("  takes drags: \(name(view)) frame \(view.convert(view.bounds, to: nil)) alpha \(shownAlpha(view)) "
                + "[\(view.registeredDraggedTypes.map(\.rawValue).prefix(12).joined(separator: " "))]")
        }
        let info = DragInfo(board: board, at: point, in: window)
        guard let view = picked(info, in: window) else { return log("drop: nothing there takes it") }
        let entered = view.draggingEntered(info)
        try? await Task.sleep(for: .milliseconds(200))
        let updated = view.draggingUpdated(info)
        log("  \(name(view)): entered \(entered.rawValue) updated \(updated.rawValue)")
        guard !updated.isEmpty else {
            view.draggingExited(info)
            return log("drop: refused")
        }
        let prepared = view.prepareForDragOperation(info)
        let performed = prepared && view.performDragOperation(info)
        if performed { view.concludeDragOperation(info) }
        view.draggingEnded(info)
        log("drop: prepared \(prepared) performed \(performed)")
    }

    /// The view AppKit itself would hand the drag to: its own search, which widens the types offered to what they conform
    /// to, looks at `isHidden` but not at opacity, and which a web view answers by its frame alone.
    private static func picked(_ info: DragInfo, in window: NSWindow) -> NSView? {
        let selector = NSSelectorFromString("_findDragTargetFrom:")
        guard window.responds(to: selector) else { return nil }
        return window.perform(selector, with: info)?.takeUnretainedValue() as? NSView
    }

    /// Every view at the point that takes drags of any kind, front first.
    private static func destinations(in view: NSView, at point: NSPoint) -> [NSView] {
        guard !view.isHidden, view.convert(view.bounds, to: nil).contains(point) else { return [] }
        var found = view.subviews.reversed().flatMap { destinations(in: $0, at: point) }
        if !view.registeredDraggedTypes.isEmpty {
            found.append(view)
        }
        return found
    }

    private static func name(_ view: NSView) -> String { String(String(describing: type(of: view)).prefix(70)) }

    private static func shownAlpha(_ view: NSView) -> CGFloat {
        sequence(first: view, next: \.superview).map { $0.alphaValue * CGFloat($0.layer?.opacity ?? 1) }.reduce(1, *)
    }
}

@MainActor
private final class DragInfo: NSObject, NSDraggingInfo {
    let draggingPasteboard: NSPasteboard
    let draggingLocation: NSPoint
    let draggingDestinationWindow: NSWindow?
    let draggingSourceOperationMask: NSDragOperation = [.copy, .link, .generic]
    let draggedImage: NSImage? = nil
    let draggingSource: Any? = nil
    let draggingSequenceNumber = Int.random(in: 1...1_000_000)
    var draggingFormation: NSDraggingFormation = .default
    var animatesToDestination = false
    var numberOfValidItemsForDrop = 1
    let springLoadingHighlight: NSSpringLoadingHighlight = .none
    var draggedImageLocation: NSPoint { draggingLocation }

    init(board: NSPasteboard, at point: NSPoint, in window: NSWindow) {
        draggingPasteboard = board
        draggingLocation = point
        draggingDestinationWindow = window
    }

    func slideDraggedImage(to screenPoint: NSPoint) {}
    func resetSpringLoading() {}
    func enumerateDraggingItems(options: NSDraggingItemEnumerationOptions, for view: NSView?, classes: [AnyClass],
                                searchOptions: [NSPasteboard.ReadingOptionKey: Any],
                                using block: @escaping (NSDraggingItem, Int, UnsafeMutablePointer<ObjCBool>) -> Void) {
        var stop = ObjCBool(false)
        for (index, object) in (draggingPasteboard.readObjects(forClasses: classes, options: searchOptions) ?? []).enumerated() {
            guard let writer = object as? any NSPasteboardWriting else { continue }
            block(NSDraggingItem(pasteboardWriter: writer), index, &stop)
            if stop.boolValue { return }
        }
    }
}
#endif
