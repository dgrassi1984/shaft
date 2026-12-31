import SHAFTKit
import SwiftUI

struct WorkWaitRow: View {
    let wait: WorkWait
    let instance: String?
    let open: (() -> Void)?
    let close: () -> Void
    @ScaledMetric(relativeTo: .body) private var iconWidth = Design.Space.s24
    #if os(macOS)
    @State private var hovering = false
    #endif

    private var closeTitle: String { String(localized: "Close") }

    var body: some View {
        HStack(spacing: Design.Space.s4) {
            if let open {
                Button(action: open) { content }
                    .buttonStyle(.plain)
            } else {
                content
            }
            #if os(macOS)
            Button(action: close) {
                Image(systemName: "xmark")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(Color.textSecondary)
                    .frame(width: 28, height: 28)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .opacity(hovering ? 1 : 0)
            .allowsHitTesting(hovering)
            .accessibilityHidden(!hovering)
            .accessibilityLabel(closeTitle)
            .help(closeTitle)
            #endif
        }
        #if os(macOS)
        .onHover { hovering = $0 }
        #else
        .swipeActions(edge: .trailing) {
            Button(closeTitle, systemImage: "xmark.circle", role: .destructive, action: close)
        }
        #endif
        .contextMenu {
            Button(closeTitle, systemImage: "xmark.circle", role: .destructive, action: close)
        }
        .accessibilityActions {
            Button(closeTitle, action: close)
        }
    }

    private var content: some View {
        let now = Date()
        return HStack(alignment: .top, spacing: Design.Space.s8) {
            Image(systemName: ["mail": "envelope", "drive": "doc.text"][wait.source] ?? "bubble.left")
                .foregroundStyle(Color.textSecondary)
                .frame(width: iconWidth)
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: Design.Space.s4) {
                Text(wait.what)
                    .font(.subheadline.weight(.medium))
                    .foregroundStyle(Color.textPrimary)
                HStack(spacing: Design.Space.s8) {
                    if !wait.person.isEmpty { Text(wait.person) }
                    if wait.due <= now {
                        Text("expired")
                    } else if let date = WorkStamp.upcoming(WorkNext(at: wait.due), now: now) {
                        Text("until \(date)")
                    }
                    if let instance { Text(instance) }
                }
                .font(Design.Text.metadata)
                .foregroundStyle(Color.textSecondary)
            }
        }
        .padding(Design.Space.s8)
        .frame(maxWidth: .infinity, alignment: .leading)
        .contentShape(Rectangle())
        .accessibilityElement(children: .combine)
    }
}
