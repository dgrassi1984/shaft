import SHAFTKit
import SwiftUI

/// Which document a window shows. Opening the same document again brings its window forward.
struct DocumentWindowRef: Codable, Hashable {
    static let windowID = "document"
    let instance: String
    let path: String
}

/// A resizable window for a document from the inspector: read, downloaded, copied; full screen; following the
/// instance's writes every 3 s. Editing and comments stay in the inspector.
struct DocumentWindow: View {
    let ref: DocumentWindowRef
    @State private var docs: DocumentsStore

    init(client: APIClient, ref: DocumentWindowRef) {
        self.ref = ref
        _docs = State(initialValue: DocumentsStore(client: client, instance: ref.instance))
    }

    var body: some View {
        DocumentPopoutPage(path: ref.path, docs: docs)
            .navigationTitle("\((ref.path as NSString).lastPathComponent) · \(ref.instance)")
            .popoutFullScreen()
    }
}
