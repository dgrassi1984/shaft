#if os(iOS)
import PDFKit
import PencilKit
import SHAFTKit
import SwiftUI

/// A PDF from a chat, to read and to write on with Apple Pencil or a finger. Send Back returns the ink to the
/// instance; until then it is kept on this device (`MarkDraft`), by the file it was drawn on.
struct PDFMarkScreen: View {
    let pdf: PDFToMark
    let instance: String
    @State private var marks: PDFMarks
    @State private var askNote = false
    @State private var askClose = false
    @State private var askClear = false
    @Environment(\.dismiss) private var dismiss
    @Environment(\.horizontalSizeClass) private var width

    init(pdf: PDFToMark, client: APIClient, instance: String, cid: String?,
         request: PDFMarkRequest? = nil,
         onAnswered: (@MainActor (String, String, SendResponse) -> Void)? = nil) {
        self.pdf = pdf
        self.instance = instance
        _marks = State(initialValue: PDFMarks(pdf: pdf, client: client, instance: instance, cid: cid,
                                              request: request ?? pdf.request, onAnswered: onAnswered))
    }

    var body: some View {
        NavigationStack {
            Group {
                if let document = marks.document {
                    PDFCanvas(document: document, marks: marks)
                        .ignoresSafeArea(edges: .bottom)
                } else {
                    ContentUnavailableView {
                        Label { Text("This PDF cannot be opened", tableName: "PDFMarks") } icon: {
                            Image(systemName: "doc.badge.ellipsis")
                        }
                    }
                }
            }
            .background(Color.canvas)
            .navigationTitle(pdf.file.lastPathComponent)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { toolbar }
        }
        .interactiveDismissDisabled()
        .disabled(marks.sending)
        .overlay {
            if marks.sending {
                ProgressView { Text("Sending your marks…", tableName: "PDFMarks") }
                    .padding(Design.Space.s16)
                    .background(.regularMaterial, in: .rect(cornerRadius: Design.Radius.card))
            }
        }
        .alert(Text("Send back to \(instance)?", tableName: "PDFMarks"), isPresented: $askNote) {
            TextField(text: $marks.note) { Text("Add a message (optional)", tableName: "PDFMarks") }
            if marks.request?.isSignature == true {
                Button { Task { if await marks.send(signed: true) { dismiss() } } } label: {
                    Text("Send as Signed", tableName: "PDFMarks")
                }
                Button { Task { if await marks.send(signed: false) { dismiss() } } } label: {
                    Text("Send as Not Signed", tableName: "PDFMarks")
                }
            } else {
                Button { Task { if await marks.send() { dismiss() } } } label: { Text("Send", tableName: "PDFMarks") }
            }
            Button("Cancel", role: .cancel) {}
        } message: {
            let summary = String(localized: "You wrote on \(marks.marked.count) of \(marks.document?.pageCount ?? 0) pages.",
                                 table: "PDFMarks")
            if marks.hasDigitalSignature {
                let warning = String(localized: "This PDF has a digital signature. Your marks may make it invalid.",
                                     table: "PDFMarks")
                Text(summary + "\n\n" + warning)
            } else {
                Text(summary)
            }
        }
        .alert(marks.problem ?? "", isPresented: Binding(get: { marks.problem != nil },
                                                        set: { if !$0 { marks.problem = nil } })) {
            Button("OK", role: .cancel) {}
        }
        .confirmationDialog(Text("Your marks have not been sent", tableName: "PDFMarks"), isPresented: $askClose,
                            titleVisibility: .visible) {
            Button { dismiss() } label: { Text("Keep for Later", tableName: "PDFMarks") }
            Button(role: .destructive) {
                if marks.clear() { dismiss() }
            } label: { Text("Discard Marks", tableName: "PDFMarks") }
        } message: {
            Text("Kept marks stay on this device for 30 days.", tableName: "PDFMarks")
        }
        .confirmationDialog(Text("Remove all your marks?", tableName: "PDFMarks"), isPresented: $askClear,
                            titleVisibility: .visible) {
            Button(role: .destructive) { marks.clear() } label: { Text("Remove All Marks", tableName: "PDFMarks") }
        }
    }

    @ToolbarContentBuilder
    private var toolbar: some ToolbarContent {
        ToolbarItem(placement: .cancellationAction) {
            Button("Done") {
                marks.collect?()
                if marks.hasMarks { askClose = true } else { dismiss() }
            }
        }
        if marks.document != nil {
            if marks.writing {
                ToolbarItemGroup(placement: .topBarTrailing) {
                    Button { marks.undoManager.undo() } label: { Image(systemName: "arrow.uturn.backward") }
                        .disabled(!marks.canUndo)
                        .accessibilityLabel("Undo")
                    if width != .compact {
                        Button { marks.undoManager.redo() } label: { Image(systemName: "arrow.uturn.forward") }
                            .disabled(!marks.canRedo)
                            .accessibilityLabel("Redo")
                    }
                }
            }
            ToolbarItem(placement: .topBarTrailing) {
                Button { marks.writing.toggle() } label: {
                    Label { Text("Write", tableName: "PDFMarks") } icon: {
                        Image(systemName: marks.writing ? "pencil.tip.crop.circle.fill" : "pencil.tip.crop.circle")
                    }
                }
                .accessibilityAddTraits(marks.writing ? .isSelected : [])
            }
            ToolbarItem(placement: .topBarTrailing) {
                Menu {
                    if marks.writing, width == .compact {        // or an iPhone's bar has no room for Send Back
                        Button { marks.undoManager.redo() } label: { Label("Redo", systemImage: "arrow.uturn.forward") }
                            .disabled(!marks.canRedo)
                    }
                    ShareLink(item: pdf.file) {
                        Label { Text("Share Original", tableName: "PDFMarks") } icon: {
                            Image(systemName: "square.and.arrow.up")
                        }
                    }
                    Button(role: .destructive) { askClear = true } label: {
                        Label { Text("Remove All Marks", tableName: "PDFMarks") } icon: { Image(systemName: "trash") }
                    }
                    .disabled(!marks.hasMarks)
                } label: { Image(systemName: "ellipsis") }
                    .accessibilityLabel("More")
            }
            if !marks.marked.isEmpty {
                ToolbarItem(placement: .confirmationAction) {
                    Button {
                        marks.collect?()
                        askNote = true
                    } label: { Text("Send Back", tableName: "PDFMarks") }
                }
            }
        }
    }

}

/// The ink on one PDF, by page.
@MainActor
@Observable
final class PDFMarks {
    let document: PDFDocument?
    let hasDigitalSignature: Bool
    let request: PDFMarkRequest?
    var writing = false
    var problem: String?
    /// The words to send with the marks.
    var note = ""
    private(set) var sending = false
    private(set) var marked: Set<Int> = []
    private var unreadable: Set<Int> = []
    var hasMarks: Bool { !marked.isEmpty || !unreadable.isEmpty }
    private(set) var canUndo = false
    private(set) var canRedo = false
    /// One for all pages, so Undo takes back the last stroke wherever it is.
    @ObservationIgnored let undoManager = UndoManager()
    /// Told when the ink changed other than by drawing: the canvases on screen show it again.
    @ObservationIgnored var redraw: (() -> Void)?
    /// Takes the ink from the canvases now: PencilKit reports a Pencil stroke a moment after it ends.
    @ObservationIgnored var collect: (() -> Void)?

    @ObservationIgnored private var drawings: [Int: PKDrawing] = [:]
    /// The same ink as bytes, as it was read or last kept.
    @ObservationIgnored private var ink: [Int: Data] = [:]
    @ObservationIgnored private var draft: MarkDraft?
    @ObservationIgnored private let onAnswered: (@MainActor (String, String, SendResponse) -> Void)?
    private let source: String
    private let sha256: String
    private let client: APIClient
    private let instance: String
    private let cid: String?

    init(pdf: PDFToMark, client: APIClient, instance: String, cid: String?,
         request: PDFMarkRequest? = nil,
         onAnswered: (@MainActor (String, String, SendResponse) -> Void)? = nil) {
        self.request = request
        self.onAnswered = onAnswered
        source = pdf.source
        self.client = client
        self.instance = instance
        self.cid = cid
        let bytes = (try? Data(contentsOf: pdf.file)) ?? Data()
        hasDigitalSignature = bytes.range(of: Data("/ByteRange".utf8)) != nil
        sha256 = MarkedPDF.digest(bytes)
        let opened = PDFDocument(data: bytes)
        document = opened?.isLocked == false && opened?.pageCount ?? 0 > 0 ? opened : nil
        writing = request != nil && document != nil
        do {
            let draft = try MarkDraft(origin: client.credential.baseURL, instance: instance, cid: cid,
                                      source: source, sha256: sha256, card: request?.card)
            self.draft = draft
            note = draft.lastText ?? ""
            for (number, data) in try draft.load(unreadable: &unreadable) {
                guard number >= 1, number <= document?.pageCount ?? 0 else {
                    unreadable.insert(number)
                    continue
                }
                do {
                    drawings[number] = try PKDrawing(data: data)
                    ink[number] = data
                } catch {                        // the other pages are still shown, and can go
                    unreadable.insert(number)
                }
            }
            marked = Set(drawings.keys)
            if !unreadable.isEmpty {
                let pages = unreadable.sorted().map(String.init).joined(separator: ", ")
                problem = String(localized: "The marks kept for these pages could not be opened: \(pages).",
                                 table: "PDFMarks")
            }
        } catch {
            problem = String(localized: "The marks kept on this device could not be opened: \(error.localizedDescription)",
                             table: "PDFMarks")
        }
    }

    /// The ink of page `number` (from 1), in points of its crop box before the page is turned: PDFKit lays a page's
    /// overlay out there and turns it with the page.
    func drawing(_ number: Int) -> PKDrawing { drawings[number] ?? PKDrawing() }

    func changed(_ number: Int, _ drawing: PKDrawing) {
        guard !sending else { return }           // what was sent is what is then removed
        let empty = drawing.strokes.isEmpty
        drawings[number] = empty ? nil : drawing
        ink[number] = empty ? nil : drawing.dataRepresentation()
        if empty { marked.remove(number) } else { marked.insert(number) }
        Task { noteUndo() }                      // Undo and Redo report the change before they count it
        do {
            try draft?.save(ink[number], page: number)
            unreadable.remove(number)
        } catch {
            problem = String(localized: "These marks could not be kept on this device: \(error.localizedDescription)",
                             table: "PDFMarks")
        }
    }

    func noteUndo() {
        canUndo = undoManager.canUndo
        canRedo = undoManager.canRedo
    }

    /// False, with the reason in `problem`, when the kept marks could not be deleted.
    @discardableResult
    func clear() -> Bool {
        do { try draft?.clear() } catch {
            problem = error.localizedDescription
            return false
        }
        drawings = [:]
        ink = [:]
        marked = []
        unreadable = []
        undoManager.removeAllActions()
        noteUndo()
        redraw?()
        return true
    }

    /// True once the server has the marks. Anything else says why and keeps them.
    func send(signed: Bool = false) async -> Bool {
        collect?()
        guard let document, !sending, !drawings.isEmpty else { return false }
        guard let draft else {
            problem = String(localized: "The marks cannot be sent: this device has no place to keep them.", table: "PDFMarks")
            return false
        }
        sending = true
        defer { sending = false }
        var pages: [Int: Data] = [:]
        do {
            let text = note.trimmingCharacters(in: .whitespacesAndNewlines)
            for (number, drawing) in drawings {
                guard let page = document.page(at: number - 1) else { continue }
                let (box, turned) = (page.bounds(for: .cropBox).size, page.rotation)
                pages[number] = try await Task.detached { try Self.picture(drawing, box: box, turned: turned) }.value
            }
            let card = request?.card
            // Only send `signed` on an explicit signed send of a signature request card.
            let signedFlag: Bool? = (card != nil && request?.isSignature == true && signed) ? true : nil
            let mid = try draft.mid(text: text, ink: ink.filter { pages[$0.key] != nil }, signed: signedFlag == true)
            let response = try await client.sendMarked(instance, MarkedPDF(
                mid: mid, text: text, cid: cid, source: source, sha256: sha256,
                pageCount: document.pageCount, pages: pages, card: card, signed: signedFlag))
            if let card {
                onAnswered?(card, mid, response)
            }
        } catch {
            let failure = APIError.from(error)
            problem = failure?.status == 404 && failure?.message.hasPrefix("Nothing at ") == true
                ? String(localized: "This server cannot take marks on a PDF yet: update SHAFT on it.", table: "PDFMarks")
                : failure?.message ?? error.localizedDescription
            return false
        }
        do {
            try draft.clear(sentPages: Set(pages.keys).subtracting(unreadable))
            return true
        } catch {
            problem = error.localizedDescription
            return false
        }
    }

    /// The whole page's ink as the page is shown, on a clear background, black as black whatever the device's
    /// appearance. It refuses ink that would leave the picture empty, so a signature is never lost unsaid.
    nonisolated static func picture(_ drawing: PKDrawing, box: CGSize, turned: Int) throws -> Data {
        let page = MarkedPDF.shown(width: box.width, height: box.height, turned: turned)
        let size = page.size
        let drawing = drawing.transformed(using: page.turn)
        guard drawing.bounds.intersects(CGRect(origin: .zero, size: size)) else {
            throw CocoaError(.fileWriteUnknown, userInfo: [NSLocalizedDescriptionKey: String(
                localized: "The marks on a page fall outside it, so nothing was sent.", table: "PDFMarks")])
        }
        var data: Data?
        UITraitCollection(userInterfaceStyle: .light).performAsCurrent {
            data = drawing.image(from: CGRect(origin: .zero, size: size),
                                 scale: MarkedPDF.scale(width: size.width, height: size.height)).pngData()
        }
        guard let data else { throw CocoaError(.fileWriteUnknown) }
        return data
    }
}

/// PDFKit's view with a PencilKit canvas over each page.
private struct PDFCanvas: UIViewRepresentable {
    let document: PDFDocument
    let marks: PDFMarks

    func makeCoordinator() -> Coordinator { Coordinator(marks: marks) }

    func makeUIView(context: Context) -> InkPDFView {
        let view = InkPDFView()
        view.marks = marks
        view.initialPage = marks.request?.firstPage
        view.backgroundColor = .clear
        view.displayMode = .singlePageContinuous
        view.pageOverlayViewProvider = context.coordinator   // before the document, or its first pages have none
        view.document = document
        view.autoScales = true
        context.coordinator.view = view
        view.onMoveToWindow = { [weak coordinator = context.coordinator] in
            Task { @MainActor in coordinator?.ensureFirstResponder() }
        }
        marks.redraw = { [weak coordinator = context.coordinator] in coordinator?.redraw() }
        marks.collect = { [weak coordinator = context.coordinator] in coordinator?.collect() }
        return view
    }

    func updateUIView(_ view: InkPDFView, context: Context) {
        context.coordinator.write(marks.writing)
    }

    static func dismantleUIView(_ view: InkPDFView, coordinator: Coordinator) {
        coordinator.write(false)
    }

    @MainActor
    final class Coordinator: NSObject, @preconcurrency PDFPageOverlayViewProvider, PKCanvasViewDelegate {
        let marks: PDFMarks
        weak var view: InkPDFView?
        private var canvases: [Int: InkCanvas] = [:]
        private var writing = false
        private var redrawing = false
        private let picker = PKToolPicker(toolItems: [
            PKToolPickerInkingItem(type: .pen, color: .black, width: 2),
            PKToolPickerInkingItem(type: .marker, color: .systemYellow),
            PKToolPickerEraserItem(type: .vector),
            PKToolPickerLassoItem(),
        ])

        init(marks: PDFMarks) {
            self.marks = marks
            super.init()
            picker.colorUserInterfaceStyle = .light
        }

        func pdfView(_ view: PDFView, overlayViewFor page: PDFPage) -> UIView? {
            guard let index = view.document?.index(for: page), index != NSNotFound else { return nil }
            if let canvas = canvases[index + 1] { return canvas }
            let canvas = InkCanvas(number: index + 1, page: page.bounds(for: .cropBox).size)
            canvas.overrideUserInterfaceStyle = .light
            canvas.drawingPolicy = UIDevice.current.userInterfaceIdiom == .phone ? .anyInput : .default
            canvas.ink = marks.drawing(index + 1)
            canvas.delegate = self
            canvas.isUserInteractionEnabled = writing
            picker.addObserver(canvas)
            if let tool = picker.selectedToolItem.tool { canvas.tool = tool }
            canvases[index + 1] = canvas
            return canvas
        }

        func pdfView(_ pdfView: PDFView, willEndDisplayingOverlayView overlayView: UIView, for page: PDFPage) {
            if let canvas = overlayView as? InkCanvas { collect(canvas) }
        }

        func collect() { canvases.values.forEach(collect) }

        private func collect(_ canvas: InkCanvas) {
            guard canvas.settled, canvas.ink != marks.drawing(canvas.number) else { return }
            marks.changed(canvas.number, canvas.ink)
        }

        func write(_ on: Bool) {
            guard let view, writing != on else { return }
            writing = on
            view.isInMarkupMode = on
            for canvas in canvases.values { canvas.isUserInteractionEnabled = on }
            picker.setVisible(on, forFirstResponder: view)
            if on { view.clearSelection(); view.becomeFirstResponder() } else { view.resignFirstResponder() }
        }

        /// Re-applies the tool picker once the view enters a window (needed when writing starts on).
        func ensureFirstResponder() {
            guard let view, writing, view.window != nil else { return }
            picker.setVisible(true, forFirstResponder: view)
            if !view.isFirstResponder {
                view.clearSelection()
                view.becomeFirstResponder()
            }
        }

        func redraw() {
            redrawing = true
            for canvas in canvases.values { canvas.ink = marks.drawing(canvas.number) }
            redrawing = false
        }

        func canvasViewDrawingDidChange(_ canvasView: PKCanvasView) {
            guard !redrawing, let canvas = canvasView as? InkCanvas, canvas.settled else { return }
            marks.changed(canvas.number, canvas.ink)
        }
    }
}

/// Holds the tool picker and Undo for every page's canvas.
final class InkPDFView: PDFView {
    var marks: PDFMarks?
    var initialPage: Int?
    var onMoveToWindow: (@MainActor () -> Void)?
    private var scrolledToInitialPage = false
    override var canBecomeFirstResponder: Bool { true }
    override var undoManager: UndoManager? { marks?.undoManager }

    override func didMoveToWindow() {
        super.didMoveToWindow()
        guard window != nil else { return }
        onMoveToWindow?()
    }

    /// The pages never get smaller than the screen's width.
    override func layoutSubviews() {
        super.layoutSubviews()
        let fit = scaleFactorForSizeToFit
        if fit > 0, abs(minScaleFactor - fit) > 0.001 { minScaleFactor = fit }
        if !scrolledToInitialPage, bounds.width > 0, bounds.height > 0,
           let pageNumber = initialPage, pageNumber > 1,
           document?.page(at: pageNumber - 1) != nil {
            scrolledToInitialPage = true
            // Wait a turn so PDFView finishes fitting its scroll view before jumping to the target page.
            Task { @MainActor [weak self] in
                guard let self, let page = self.document?.page(at: pageNumber - 1) else { return }
                self.go(to: page)
            }
        }
    }
}

/// One page's canvas. The ink is kept in the page's points whatever size PDFKit gives the canvas, so it stays where it
/// was written.
final class InkCanvas: PKCanvasView {
    let number: Int
    private let page: CGSize
    private var pending: PKDrawing?
    private var factor: CGFloat = 0
    /// False while the canvas has no size yet, or is being resized: its drawing is not the operator's then.
    private(set) var settled = false

    init(number: Int, page: CGSize) {
        self.number = number
        self.page = page
        super.init(frame: CGRect(origin: .zero, size: page))
        backgroundColor = .clear
        isOpaque = false
        isScrollEnabled = false
        contentInsetAdjustmentBehavior = .never
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError("not from a nib") }

    /// The page's ink, in the page's points.
    var ink: PKDrawing {
        get { pending ?? (factor == 1 ? drawing : drawing.transformed(using: CGAffineTransform(scaleX: 1 / factor, y: 1 / factor))) }
        set {
            guard factor > 0 else { pending = newValue; return }
            pending = nil
            settled = false
            drawing = factor == 1 ? newValue : newValue.transformed(using: CGAffineTransform(scaleX: factor, y: factor))
            settled = true
        }
    }

    /// PencilKit does not draw ink it was given before it was on screen: give it again once it is.
    override func didMoveToWindow() {
        super.didMoveToWindow()
        guard window != nil else { return }
        Task {
            guard factor > 0 else { return }
            let kept = ink
            guard !kept.strokes.isEmpty else { return }
            ink = PKDrawing()
            ink = kept
        }
    }

    override func layoutSubviews() {
        super.layoutSubviews()
        let next = page.width > 0 ? bounds.width / page.width : 0
        guard next > 0, abs(next - factor) > 0.001 else { return }
        let kept = factor > 0 || pending != nil ? ink : PKDrawing()
        factor = next
        ink = kept
    }
}
#endif
