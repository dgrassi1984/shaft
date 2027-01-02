import Foundation
import SHAFTKit
import WebKit

/// Copy on the code blocks of an artifact's page and of a document in the editor's read mode, as the chat's have. The
/// page side is `code-copy.js` (built from apps/shaft/Editor/src, bundled in `editor/`): its buttons float over the page
/// and change nothing in it. It runs in a world of its own, the only one with the handler, so a page's scripts cannot
/// write the clipboard.
@MainActor
enum CodeCopy {
    static let world = WKContentWorld.world(name: "SHAFTCodeCopy")
    private static let handlerName = "shaftCodeCopy"
    /// The bundled script; nil leaves the buttons out.
    static let script: String? = Bundle.main
        .url(forResource: "code-copy", withExtension: "js", subdirectory: "editor")
        .flatMap { try? String(contentsOf: $0, encoding: .utf8) }

    static func install(in configuration: WKWebViewConfiguration, script: String? = script,
                        copy: @escaping (String) -> Void = Clipboard.copy) {
        let labels = ["copy": String(localized: "Copy code"), "copied": String(localized: "Copied")]
        guard let script, let encoded = try? JSONEncoder().encode(labels) else { return }
        let source = "window.__shaftCodeCopyLabels = \(String(decoding: encoded, as: UTF8.self));\n" + script
        let controller = configuration.userContentController
        controller.addScriptMessageHandler(ReplyHandler(copy: copy), contentWorld: world, name: handlerName)
        controller.addUserScript(WKUserScript(source: source, injectionTime: .atDocumentStart,
                                              forMainFrameOnly: true, in: world))
    }

    private final class ReplyHandler: NSObject, WKScriptMessageHandlerWithReply {
        let copy: (String) -> Void

        init(copy: @escaping (String) -> Void) {
            self.copy = copy
        }

        func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage,
                                   replyHandler: @escaping @MainActor (Any?, String?) -> Void) {
            guard message.frameInfo.isMainFrame, let text = message.body as? String, !text.isEmpty else {
                replyHandler(false, nil)
                return
            }
            UXControlLog.used("copy_code", title: nil, at: UXPlace(file: #fileID, line: #line, function: #function))
            copy(text)
            replyHandler(true, nil)
        }
    }
}
