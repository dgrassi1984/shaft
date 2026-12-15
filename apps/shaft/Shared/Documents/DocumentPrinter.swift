import SHAFTKit
import SwiftUI
import WebKit
#if os(macOS)
import AppKit
#else
import UIKit
#endif

/// Print… for a document: its Markdown laid out by the pop out's own editor (`DocumentRichEditorView`, read mode, no
/// comment marks) in a web view of its own that never shows, then the system's print panel (NSPrintOperation on the
/// Mac, UIPrintInteractionController on iPhone and iPad). Always light, whatever the app's appearance: paper is white.
/// The text is set at the Print Text Size (`PrintTextSize`), as the pop out's zoom sets it on screen; the Mac's own
/// Scale field is not offered: WebKit does not lay a page out again when it changes under an open panel.
@MainActor
@Observable
final class DocumentPrinter {
    static let shared = DocumentPrinter()

    /// A document is being laid out or its print panel is up: another Print… waits for it.
    private(set) var busy = false

    /// The page's look on paper: light colours, no editor toolbar, the text across the page's width. Set through the
    /// CSSOM, which the page's Content-Security-Policy allows (an inline style element it would refuse).
    /// The colours are the design system's (`Design.Paper`).
    private static let paperStyle = """
    (() => {
      const page = document.body.style;
      page.colorScheme = 'light';
      for (const [k, v] of [\(Design.Paper.editorVariables.map { "['\($0.0)', '\($0.1)']" }.joined(separator: ", "))])
        page.setProperty(k, v);
      page.background = '\(Design.Paper.background)';
      for (const bar of document.querySelectorAll('.shaft-editor-toolbar')) bar.style.display = 'none';
      for (const text of document.querySelectorAll('.ProseMirror')) {
        text.style.maxWidth = 'none';
        text.style.minHeight = '0';
        text.style.padding = '0';
      }
      return document.querySelectorAll('.ProseMirror').length;
    })()
    """

    static let loadTimeout: Duration = .seconds(15)

    /// Lays `markdown` out and opens the print panel. Throws when the page could not be laid out; a cancelled panel is
    /// not an error.
    func print(markdown: String, title: String) async throws {
        guard !busy else { throw DocumentPrintError.busy }
        busy = true
        defer { busy = false }
        let bridge = EditorBridge(markdown: markdown, zoom: PrintTextSize.current, mode: .view)
        let view = DocumentRichEditorView(bridge: bridge).make()
        let host = Host(view)
        defer { host.close() }
        let deadline = ContinuousClock.now + Self.loadTimeout
        while !bridge.loaded {
            if let failure = bridge.failure { throw DocumentPrintError.layout(failure) }
            guard ContinuousClock.now < deadline else { throw DocumentPrintError.layout(nil) }
            try await Task.sleep(for: .milliseconds(50))
        }
        guard (try? await view.evaluateJavaScript(Self.paperStyle)) as? Int ?? 0 > 0 else {
            throw DocumentPrintError.layout(nil)
        }
        try await host.print(title: title)
    }
}

enum DocumentPrintError: LocalizedError {
    case busy, unavailable
    case layout(String?)

    var errorDescription: String? {
        switch self {
        case .busy: String(localized: "Another document is being printed.")
        case .unavailable: String(localized: "Printing is not available here.")
        case .layout(let why): why.map { String(localized: "Could not lay the document out for printing: \($0)") }
            ?? String(localized: "Could not lay the document out for printing.")
        }
    }
}

#if os(macOS)
extension DocumentPrinter {
    /// The web view's window: off screen, never shown, light. WebKit lays a page out for printing only in a window.
    @MainActor
    fileprivate final class Host {
        let view: WKWebView
        private let window: NSWindow

        init(_ view: WKWebView) {
            self.view = view
            window = NSWindow(contentRect: NSRect(x: -20000, y: -20000, width: 720, height: 960), styleMask: .borderless,
                              backing: .buffered, defer: false)
            window.isReleasedWhenClosed = false
            window.appearance = NSAppearance(named: .aqua)
            view.appearance = NSAppearance(named: .aqua)
            view.frame = window.contentLayoutRect
            window.contentView = view
        }

        func close() {
            window.contentView = nil
            window.close()
        }

        func print(title: String) async throws {
            guard let parent = NSApp.keyWindow ?? NSApp.mainWindow ?? NSApp.orderedWindows.first(where: { $0.isVisible && $0.canBecomeMain }),
                  parent.attachedSheet == nil,
                  let info = NSPrintInfo.shared.copy() as? NSPrintInfo else { throw DocumentPrintError.unavailable }
            info.topMargin = 54
            info.bottomMargin = 54
            info.leftMargin = 54
            info.rightMargin = 54
            info.horizontalPagination = .fit
            info.verticalPagination = .automatic
            info.isHorizontallyCentered = false
            info.isVerticallyCentered = false
            info.jobDisposition = .spool
            #if DEBUG
            // A dev run prints to a PDF in this folder, with no panel: a script cannot press Print.
            let folder = ProcessInfo.processInfo.environment["SHAFT_DEV_SAVE_DIR"]
            if let folder {
                info.jobDisposition = .save
                info.dictionary()[NSPrintInfo.AttributeKey.jobSavingURL.rawValue] =
                    URL(filePath: folder).appending(path: SavedDocument.name("\(title)-print.pdf", path: "\(title).pdf"))
            }
            #else
            let folder: String? = nil
            #endif
            let operation = view.printOperation(with: info)
            operation.view?.frame = view.bounds
            operation.jobTitle = title
            operation.showsPrintPanel = folder == nil
            operation.showsProgressPanel = folder == nil
            _ = await withCheckedContinuation { continuation in
                let delegate = PrintDelegate(continuation)
                operation.runModal(for: parent, delegate: delegate,
                                   didRun: #selector(PrintDelegate.finished(_:success:context:)),
                                   contextInfo: Unmanaged.passRetained(delegate).toOpaque())
            }
        }
    }
}

/// AppKit calls `finished` on the print operation's own thread (as `DeckPrintDelegate`).
private final class PrintDelegate: NSObject, Sendable {
    private let continuation: CheckedContinuation<Bool, Never>

    init(_ continuation: CheckedContinuation<Bool, Never>) { self.continuation = continuation }

    @objc nonisolated func finished(_ operation: NSPrintOperation, success: Bool, context: UnsafeMutableRawPointer?) {
        guard let context else { return }
        let retained = Unmanaged<PrintDelegate>.fromOpaque(context).takeRetainedValue()
        retained.continuation.resume(returning: success)
    }
}
#else
extension DocumentPrinter {
    /// The web view sits, invisible, in the key window while it is laid out and printed: a print formatter of a web view
    /// outside any window prints blank pages.
    @MainActor
    fileprivate final class Host {
        let view: WKWebView

        init(_ view: WKWebView) {
            self.view = view
            view.overrideUserInterfaceStyle = .light
            view.frame = CGRect(x: 0, y: 0, width: 612, height: 792)
            view.alpha = 0.01
            view.isUserInteractionEnabled = false
            Self.keyWindow?.insertSubview(view, at: 0)
        }

        func close() { view.removeFromSuperview() }

        static var keyWindow: UIWindow? {
            UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }
                .flatMap(\.windows).first(where: \.isKeyWindow)
        }

        func print(title: String) async throws {
            guard UIPrintInteractionController.isPrintingAvailable, let window = Self.keyWindow else {
                throw DocumentPrintError.unavailable
            }
            let formatter = view.viewPrintFormatter()
            formatter.perPageContentInsets = UIEdgeInsets(top: 54, left: 54, bottom: 54, right: 54)
            let controller = UIPrintInteractionController.shared
            let info = UIPrintInfo(dictionary: nil)
            info.outputType = .general
            info.jobName = title
            controller.printInfo = info
            controller.printFormatter = formatter
            defer { controller.printFormatter = nil }
            let (results, result) = AsyncStream<Error?>.makeStream(bufferingPolicy: .bufferingOldest(1))
            let completion: UIPrintInteractionController.CompletionHandler = { _, _, error in
                result.yield(error)
                result.finish()
            }
            let presented: Bool
            if window.traitCollection.userInterfaceIdiom == .pad {
                let anchor = CGRect(x: window.bounds.maxX - 60, y: window.safeAreaInsets.top, width: 1, height: 1)
                presented = controller.present(from: anchor, in: window, animated: true, completionHandler: completion)
            } else {
                presented = controller.present(animated: true, completionHandler: completion)
            }
            guard presented else { throw DocumentPrintError.unavailable }
            var iterator = results.makeAsyncIterator()
            if let error = await iterator.next() ?? nil { throw error }
        }
    }
}
#endif
