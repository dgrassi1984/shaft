import SHAFTKit
import SwiftUI
import WebKit

struct ArtifactsPanel: View {
    @Environment(ChatScreenModel.self) private var screen
    @State private var artifacts: ArtifactsStore
    @State private var path: [String] = []

    init(store: InstancesStore, instance: String) {
        _artifacts = State(initialValue: ArtifactsStore(client: store.client, instance: instance))
    }

    var body: some View {
        NavigationStack(path: $path) {
            List(artifacts.list?.artifacts ?? []) { entry in
                NavigationLink(value: entry.slug) { ArtifactRow(entry: entry) }
                    .listRowBackground(Color.clear)
                    .listRowSeparatorTint(Color.hairline)
            }
            .listStyle(.plain)
            .scrollContentBackground(.hidden)
            .background(Color.elevated)
            .overlay {
                if let error = artifacts.error, path.isEmpty, artifacts.list == nil {
                    Text(error.message).foregroundStyle(Color.danger).padding()
                } else if artifacts.list?.artifacts.isEmpty == true {
                    ContentUnavailableView {
                        Label("No artifacts yet.", systemImage: "chart.bar.xaxis")
                    } description: {
                        Text("Ask the instance for a dashboard or a page it keeps up to date: it shows here, and stays current as the instance updates it.")
                    }
                } else if artifacts.list == nil {
                    ProgressView()
                }
            }
            .refreshable { await artifacts.refresh() }
            .navigationTitle("Artifacts")
            .navigationDestination(for: String.self) { slug in
                ArtifactDetail(slug: slug, artifacts: artifacts)
            }
            #if os(iOS)
            .navigationBarTitleDisplayMode(.inline)
            #endif
            .toolbar {
                #if os(macOS)
                InspectorHeader(title: "Artifacts", symbol: "xmark", label: "Close the artifacts",
                                action: { screen.showDocuments = false }) { EmptyView() }
                #else
                ToolbarItem(placement: .cancellationAction) {
                    Button { screen.showDocuments = false } label: { Image(systemName: "xmark") }
                        .accessibilityLabel("Close the artifacts")
                }
                #endif
            }
            #if os(macOS)
            .inspectorPage()
            #endif
        }
        .onChange(of: path) {
            if path.isEmpty { artifacts.close() }
        }
        .task {
            await artifacts.refresh()
            while !Task.isCancelled {
                do {
                    try await Task.sleep(for: .seconds(3))
                } catch {
                    break
                }
                await artifacts.follow()
            }
        }
    }
}

/// An artifact in the list, as a document's row reads: its title, when it last changed and its size, and how many
/// problems it has (what it names but lacks, or asks of the network), which the page lists above itself.
private struct ArtifactRow: View {
    let entry: ArtifactEntry
    @ScaledMetric(relativeTo: .body) private var iconWidth = Design.Space.s24
    @Environment(\.dynamicTypeSize) private var typeSize

    var body: some View {
        let large = typeSize.isAccessibilitySize
        HStack(alignment: large ? .firstTextBaseline : .center, spacing: Design.Space.s12) {
            Image(systemName: "chart.bar.doc.horizontal")
                .foregroundStyle(Color.brand)
                .frame(width: iconWidth)
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: Design.Space.s4) {
                Text(entry.title)
                    .foregroundStyle(Color.textPrimary)
                    .lineLimit(large ? nil : 1)
                    .truncationMode(.tail)
                Text("\(Stamp.short(entry.mtime)) · \(DocsTree.size(entry.bytes))")
                    .font(Design.Text.metadata)
                    .foregroundStyle(Color.textSecondary)
                if large { problemCount }
            }
            Spacer(minLength: 0)
            if !large { problemCount }
        }
        .frame(minHeight: 44)
        .alignmentGuide(.listRowSeparatorLeading) { $0[.leading] + iconWidth + Design.Space.s12 }
        .accessibilityElement(children: .combine)
    }

    @ViewBuilder
    private var problemCount: some View {
        if !entry.problems.isEmpty {
            HStack(spacing: Design.Space.s4) {
                Image(systemName: "exclamationmark.triangle")
                Text("\(entry.problems.count)")
            }
            .font(Design.Text.pill)
            .foregroundStyle(Color.warning)
            .accessibilityElement(children: .ignore)
            .accessibilityLabel(entry.problems.count == 1 ? "1 problem" : "\(entry.problems.count) problems")
        }
    }
}

private struct ArtifactDetail: View {
    let slug: String
    let artifacts: ArtifactsStore
    @Environment(\.dismiss) private var dismiss
    #if os(macOS)
    @Environment(\.openWindow) private var openWindow
    #else
    @State private var fullScreen = false
    #endif

    var body: some View {
        let title = ArtifactPageView.title(of: slug, in: artifacts)
        ArtifactPageView(slug: slug, artifacts: artifacts)
            .navigationTitle(title)
            #if os(macOS)
            .toolbar {
                InspectorHeader(title: title, symbol: "chevron.left", label: "Back", action: { dismiss() }) {
                    Button {
                        openWindow(id: ArtifactWindowRef.windowID,
                                   value: ArtifactWindowRef(instance: artifacts.instance, slug: slug))
                    } label: { Image(systemName: "arrow.up.left.and.arrow.down.right") }
                        .accessibilityLabel("Open full screen")
                        .help("Open full screen")
                }
            }
            .inspectorPage()
            #else
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .primaryAction) {
                    Button { fullScreen = true } label: { Image(systemName: "arrow.up.left.and.arrow.down.right") }
                        .accessibilityLabel("Open full screen")
                }
            }
            .fullScreenCover(isPresented: $fullScreen) {
                // The same store, so the page follows the instance's changes here too (the panel's loop keeps
                // running under the cover); its own web view, made the same way as the panel's (ArtifactWebView).
                NavigationStack {
                    ArtifactPageView(slug: slug, artifacts: artifacts)
                        .navigationTitle(ArtifactPageView.title(of: slug, in: artifacts))
                        .navigationBarTitleDisplayMode(.inline)
                        .toolbar {
                            ToolbarItem(placement: .cancellationAction) {
                                Button { fullScreen = false } label: { Image(systemName: "arrow.down.right.and.arrow.up.left") }
                                    .accessibilityLabel("Close full screen")
                            }
                        }
                }
            }
            #endif
            .task { await artifacts.load(slug) }
    }
}

/// One artifact's page: what is wrong with it or out of date, then the page in its sandboxed web view
/// (ArtifactWebView), with every link it follows confirmed first. The panel, the iPhone/iPad full-screen cover and the
/// Mac's full-screen window (ArtifactWindow) all show it this way; the caller loads `slug` into `artifacts`.
struct ArtifactPageView: View {
    let slug: String
    let artifacts: ArtifactsStore
    @State private var rules: WKContentRuleList?
    @State private var rulesFailed = false
    @State private var link: URL?
    @Environment(\.openURL) private var openURL

    static func title(of slug: String, in artifacts: ArtifactsStore) -> String {
        artifacts.open.flatMap { $0.slug == slug ? $0.title : nil }
            ?? artifacts.list?.artifacts.first { $0.slug == slug }?.title ?? slug
    }

    var body: some View {
        let page = artifacts.open.flatMap { $0.slug == slug ? $0 : nil }
        VStack(spacing: 0) {
            if let error = artifacts.error {
                VStack(spacing: Design.Space.s8) {
                    Text(error.message).foregroundStyle(Color.danger)
                    Button("Try again") { Task { await artifacts.load(slug) } }
                }
                .padding()
            }
            if let stale = artifacts.stale {
                Label(stale, systemImage: "exclamationmark.triangle")
                    .font(.footnote)
                    .foregroundStyle(Color.warning)
                    .padding(Design.Space.s12)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
            if let page, !page.problems.isEmpty {
                VStack(alignment: .leading, spacing: Design.Space.s4) {
                    ForEach(Array(page.problems.enumerated()), id: \.offset) { _, problem in
                        Label(problem, systemImage: "exclamationmark.triangle")
                    }
                }
                .font(.footnote)
                .foregroundStyle(Color.warning)
                .padding(Design.Space.s12)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(Color.warning.opacity(0.12))
            }
            if rulesFailed {
                Text("This artifact could not be opened: the filter that keeps it off the network could not be set up. Close it and open it again.")
                    .foregroundStyle(Color.danger)
                    .padding()
            } else if let page, let rules {
                ArtifactWebView(page: page, rules: rules, openLink: { link = $0 })
            } else if artifacts.error == nil {
                ProgressView()
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(Color.elevated)
        .confirmationDialog("Open this link in the browser?", isPresented: Binding(
            get: { link != nil }, set: { if !$0 { link = nil } }), titleVisibility: .visible, presenting: link) { url in
            Button("Open \(url.host() ?? "link")") { openURL(url) }
            Button("Cancel", role: .cancel) {}
        } message: { url in
            Text(url.absoluteString)
        }
        .task {
            rules = try? await ArtifactWebView.compileRules()
            rulesFailed = rules == nil
        }
    }
}
