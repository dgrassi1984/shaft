import SHAFTKit
import SwiftUI

/// What's new, at the foot of the sidebar: a quiet row under the chats that opens the server's release notes.
struct WhatsNewFooter: View {
    var open: () -> Void

    var body: some View {
        VStack(spacing: 0) {
            Divider().overlay(Color.hairline)
            Button(action: open) {
                Label("What's new", systemImage: "sparkles")
                    .font(.callout)
                    .foregroundStyle(Color.textSecondary)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.horizontal, Design.Space.s16)
                    .padding(.vertical, Design.Space.s12)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityHint("Opens the release notes")
        }
        .background(Color.elevated)
    }
}

/// The server's release notes in a sheet, newest first (`GET /app/v1/changelog`): each release's tag, its day, a
/// Running mark on the one the server runs, its summary, and its notes as Markdown.
struct WhatsNewSheet: View {
    let client: APIClient?
    @Environment(\.dismiss) private var dismiss
    @State private var phase: Phase = .loading

    enum Phase: Equatable {
        case loading
        case loaded([ChangelogRelease])
        case failed(String)
    }

    var body: some View {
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
        .task { await load() }
        #else
        NavigationStack {
            content
                .navigationTitle("What's new")
                .navigationBarTitleDisplayMode(.inline)
                .toolbar { ToolbarItem(placement: .confirmationAction) { Button("Done") { dismiss() } } }
        }
        .task { await load() }
        #endif
    }

    @ViewBuilder private var content: some View {
        switch phase {
        case .loading:
            ProgressView().frame(maxWidth: .infinity, maxHeight: .infinity).background(Color.canvas)
        case .failed(let message):
            ContentUnavailableView {
                Label("No release notes", systemImage: "sparkles")
            } description: {
                Text(message)
            } actions: {
                Button("Try Again") { Task { await load() } }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .background(Color.canvas)
        case .loaded(let releases) where releases.isEmpty:
            ContentUnavailableView("No release notes yet", systemImage: "sparkles",
                                   description: Text("The server has no tagged releases to describe."))
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .background(Color.canvas)
        case .loaded(let releases):
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 0) {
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

    private func load() async {
        guard let client else {
            phase = .failed("This device is not paired with a server.")
            return
        }
        if case .failed = phase { phase = .loading }
        do {
            phase = .loaded(try await client.changelog().releases)
        } catch let error as APIError where error.code == "not_found" {
            phase = .failed("This server is older than What's new. Update the server to see its release notes here.")
        } catch let error as APIError {
            phase = .failed(error.message)
        } catch {
            phase = .failed(error.localizedDescription)
        }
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
                .textSelection(.enabled)
                .frame(maxWidth: .infinity, alignment: .leading)
        }
        .accessibilityElement(children: .contain)
    }
}
