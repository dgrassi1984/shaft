import SHAFTKit
import SwiftUI

// A page says it is empty only once every source it needs has answered. Until then it says it is loading, or shows the
// rows it last knew with "Updating…"; a failed read says so, with Try Again.

/// Rows already here while a newer answer is on its way.
struct LoadUpdating: View {
    var body: some View {
        HStack(spacing: Design.Space.s8) {
            ProgressView().controlSize(.small).accessibilityHidden(true)
            Text("Updating…")
                .font(.footnote)
                .foregroundStyle(Color.textSecondary)
        }
    }
}

/// Nothing to show yet, and not known to be empty: every source has still to answer.
struct LoadPending: View {
    let title: LocalizedStringKey

    init(_ title: LocalizedStringKey) { self.title = title }

    var body: some View {
        VStack(spacing: Design.Space.s8) {
            ProgressView().accessibilityHidden(true)
            Text(title).foregroundStyle(Color.textSecondary)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }
}

struct LoadRetryButton: View {
    let retry: @MainActor () async -> Void
    @State private var retrying = false

    var body: some View {
        Button {
            retrying = true
            Task {
                await retry()
                retrying = false
            }
        } label: {
            HStack {
                if retrying { ProgressView().controlSize(.mini).accessibilityHidden(true) }
                Text("Try Again")
            }
        }
        .buttonStyle(.bordered)
        .disabled(retrying)
    }
}

/// Reads that failed, by instance ("" for none), with Try Again. The rows already here stay.
struct LoadWarnings: View {
    let failures: [String: String]
    let showInstance: Bool
    let retry: @MainActor () async -> Void

    init(failures: [String: String], showInstance: Bool, retry: @escaping @MainActor () async -> Void) {
        self.failures = failures
        self.showInstance = showInstance
        self.retry = retry
    }

    init(_ message: String?, retry: @escaping @MainActor () async -> Void) {
        self.init(failures: message.map { ["": $0] } ?? [:], showInstance: false, retry: retry)
    }

    var body: some View {
        if !failures.isEmpty {
            VStack(alignment: .leading, spacing: Design.Space.s8) {
                ForEach(failures.keys.sorted(), id: \.self) { name in
                    if let message = failures[name] {
                        Label(showInstance && !name.isEmpty ? "\(name): \(message)" : message,
                              systemImage: "exclamationmark.triangle")
                            .font(.footnote)
                            .foregroundStyle(Color.warning)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
                LoadRetryButton(retry: retry)
            }
        }
    }
}
