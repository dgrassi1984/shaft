import SHAFTKit
import SwiftUI

/// What's new, at the foot of the sidebar: a quiet row under the chats that opens the server's release notes.
struct WhatsNewFooter: View {
    var open: () -> Void

    /// Lower on an iPad, whose landscape sidebar is short (HeartbeatRow.height).
    @MainActor private static var vertical: CGFloat {
        #if os(iOS)
        UIDevice.current.userInterfaceIdiom == .pad ? Design.Space.s8 : Design.Space.s12
        #else
        Design.Space.s12
        #endif
    }

    var body: some View {
        VStack(spacing: 0) {
            Divider().overlay(Color.hairline)
            Button(action: open) {
                label
                    .font(.callout)
                    .foregroundStyle(Color.textSecondary)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    #if os(iOS)
                    .padding(.horizontal, SidebarMetrics.contentLeading)
                    #else
                    .padding(.horizontal, Design.Space.s16)
                    #endif
                    .padding(.vertical, Self.vertical)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityHint("Opens the release notes")
        }
        .background(Color.elevated)
    }

    /// On iOS its mark in the rows' state column and its words in their name column, as the rows above it.
    @ViewBuilder private var label: some View {
        #if os(iOS)
        HStack(spacing: SidebarMetrics.stateGap) {
            Image(systemName: "sparkles").frame(width: SidebarMetrics.state).accessibilityHidden(true)
            Text("What's new")
        }
        .accessibilityElement(children: .combine)
        #else
        Label("What's new", systemImage: "sparkles")
        #endif
    }
}

/// The server's release notes in a sheet, newest first (`GET /app/v1/changelog`): each release's tag, its day, a
/// Running mark on the one the server runs, its summary, and its notes as Markdown.
struct WhatsNewSheet: View {
    let store: InstancesStore?
    @Environment(\.dismiss) private var dismiss
    #if os(macOS)
    @Environment(\.serverUpdater) private var updater
    #endif
    @State private var phase: Phase = .loading
    @State private var restartStatus: ServerRestart?
    @State private var loadGeneration = 0
    @State private var releasesRead = ReadState()

    private var restarter: ServerRestarter? { store?.serverRestarter }
    private var restarted: Bool { (restarter?.completions ?? 0) > 0 }

    enum Phase: Equatable {
        case loading
        case loaded([ChangelogRelease])
        case failed(String)
        case olderServer
    }

    var body: some View {
        sheet.uxScreen("whats.new").task(id: restarter?.completions) { await load() }
            #if os(macOS)
            .onChange(of: updater?.phase) { _, phase in
                if phase == .done { Task { await load() } }
            }
            #endif
    }

    @ViewBuilder private var sheet: some View {
        #if os(macOS)
        VStack(spacing: 0) {
            HStack(spacing: Design.Space.s12) {
                Text("What's new").font(.headline).foregroundStyle(Color.textPrimary)
                Spacer()
                Button("Done") { dismiss() }.keyboardShortcut(.cancelAction)
            }
            .padding(Design.Space.s16)
            Divider().overlay(Color.hairline)
            content
        }
        .frame(minWidth: 520, idealWidth: 640, minHeight: 480, idealHeight: 680)
        .background(Color.canvas)
        #else
        NavigationStack {
            content
                .navigationTitle("What's new")
                .navigationBarTitleDisplayMode(.inline)
                .toolbar { ToolbarItem(placement: .confirmationAction) { Button("Done") { dismiss() } } }
        }
        #endif
    }

    @ViewBuilder private var content: some View {
        switch phase {
        case .loading:
            Group {
                if let restarter, restarter.phase == .running {
                    ServerRestartFeedback(restarter: restarter)
                } else {
                    LoadPending("Loading release notes…")
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .background(Color.canvas)
        case .failed(let message):
            failure(message)
        case .olderServer:
            failure(restarted
                    ? "The server restarted and is still older than What's new. Update the server to see its notes."
                    : "This server is older than What's new. Update the server to see its release notes here.")
        case .loaded(let releases):
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 0) {
                    restartRow
                    LoadWarnings(releasesRead.failure) { await load() }
                    if releasesRead.isUpdating(hasRows: !releases.isEmpty) {
                        LoadUpdating()
                    } else if releasesRead.isPending(hasRows: !releases.isEmpty) {
                        LoadPending("Loading release notes…")
                    } else if releasesRead.isEmpty(hasRows: !releases.isEmpty) {
                        ContentUnavailableView("No release notes yet", systemImage: "sparkles",
                                               description: Text("The server has no tagged releases to describe."))
                            .frame(maxWidth: .infinity)
                    }
                    ForEach(Array(releases.enumerated()), id: \.element.id) { index, release in
                        if index > 0 { Divider().overlay(Color.hairline).padding(.vertical, Design.Space.s20) }
                        ReleaseNotes(release: release)
                    }
                }
                .readingColumn()
                .padding(.vertical, Design.Space.s20)
            }
            .readingTextSize()
            .background(Color.canvas)
        }
    }

    private func failure(_ message: String) -> some View {
        ScrollView {
            VStack(spacing: Design.Space.s16) {
                ContentUnavailableView {
                    Label("Could not load release notes", systemImage: "sparkles")
                } description: {
                    Text(message)
                } actions: {
                    HStack(spacing: Design.Space.s12) {
                        LoadRetryButton { await load() }
                            .disabled(restarter?.phase == .running)
                        if let restarter { ServerRestartButton(restarter: restarter) }
                    }
                    .fixedSize()            // the actions' width cut "Restart Server" short
                    #if os(macOS)
                    .disabled(updater?.phase == .running)
                    #endif
                }
                if let restarter { ServerRestartFeedback(restarter: restarter) }
                #if os(macOS)
                if phase == .olderServer, let updater {
                    UpdateServerRows(updater: updater)
                        .frame(maxWidth: Design.measure, alignment: .leading)
                        .disabled(restarter?.phase == .running)
                        .task { if updater.check == .idle { updater.checkForUpdate() } }
                }
                #endif
            }
            .padding(Design.Space.s16)
            .frame(maxWidth: .infinity)
        }
        .background(Color.canvas)
    }

    @ViewBuilder private var restartRow: some View {
        if let restarter, let status = restartStatus, !status.stale.isEmpty {
            VStack(alignment: .leading, spacing: Design.Space.s8) {
                if status.stale == ["scheduler"], restarted || status.state == "done" {
                    Text("The scheduler restarts when its runs end.")
                    ServerRestartNowButton(restarter: restarter)
                } else {
                    Text("The server was updated but still runs the old code.")
                    HStack(spacing: Design.Space.s16) {
                        ServerRestartButton(restarter: restarter).foregroundStyle(Color.brand)
                        ServerRestartNowButton(restarter: restarter)
                    }
                    .buttonStyle(.borderless)
                }
                ServerRestartFeedback(restarter: restarter)
            }
            .font(.footnote)
            .foregroundStyle(Color.textSecondary)
            .padding(.bottom, Design.Space.s16)
        } else if let restarter {
            ServerRestartFeedback(restarter: restarter)
        }
    }

    private func load() async {
        guard let store else {
            phase = .failed("This device is not paired with a server.")
            return
        }
        loadGeneration += 1
        let request = loadGeneration
        await store.client.restoreCached("/app/v1/changelog", as: ChangelogResponse.self,
                                         if: { phase == .loading && loadGeneration == request && request == 1 }) { value, _ in
            phase = .loaded(value.releases)
        }
        guard loadGeneration == request, !Task.isCancelled else { return }
        async let status = store.serverRestarter.status()
        do {
            let releases = try await store.client.changelog().releases
            guard loadGeneration == request, !Task.isCancelled else { return }
            phase = .loaded(releases)
            releasesRead.succeed()
        } catch {
            guard loadGeneration == request, !Task.isCancelled, let error = APIError.from(error) else { return }
            if case .loaded = phase {
                releasesRead.fail(error)
            } else {
                phase = error.status == 404 && error.code == "not_found" ? .olderServer : .failed(error.message)
            }
        }
        let answer = await status
        guard loadGeneration == request, !Task.isCancelled else { return }
        restartStatus = answer
    }
}

private struct ReleaseNotes: View {
    let release: ChangelogRelease

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            HStack(alignment: .firstTextBaseline, spacing: Design.Space.s8) {
                Text(verbatim: release.tag)
                    .font(.title3.weight(.semibold))
                    .foregroundStyle(Color.textPrimary)
                if release.running {
                    Text("Running")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(Color.onAccent)
                        .padding(.horizontal, 7).padding(.vertical, 2)
                        .background(Capsule().fill(Color.brand))
                        .accessibilityLabel("The server runs this release")
                }
                Spacer(minLength: Design.Space.s8)
                Text(verbatim: release.shownDate)
                    .font(.subheadline)
                    .foregroundStyle(Color.textSecondary)
            }
            if !release.title.isEmpty {
                Text(verbatim: release.title.prefix(1).uppercased() + release.title.dropFirst())
                    .font(.headline)
                    .foregroundStyle(Color.textPrimary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            MarkdownText(source: release.body)
                .environment(\.openURL, ChatLink.action(instance: nil, open: nil))
                .textSelection(.enabled)
                .frame(maxWidth: .infinity, alignment: .leading)
        }
        .accessibilityElement(children: .contain)
    }
}
