import SHAFTKit
import SwiftUI

/// Asks whether a quiet or long meeting recording should go on or stop, with a live countdown when it will stop on
/// its own. Shown under the recording pill and in Meetings' recording controls.
struct MeetingEndQuestionView: View {
    let question: MeetingEndQuestion
    let keep: () -> Void
    let stop: () -> Void

    #if os(iOS)
    private static let buttonHeight: CGFloat = 44
    #else
    private static let buttonHeight: CGFloat = 28
    #endif

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            HStack(alignment: .firstTextBaseline, spacing: Design.Space.s8) {
                Text(question.headline)
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(Color.textPrimary)
                if let stopsAt = question.stopsAt {
                    Spacer(minLength: Design.Space.s4)
                    let now = Date.now
                    Text(timerInterval: now...max(now, stopsAt), countsDown: true)
                        .monospacedDigit()
                        .font(.subheadline.weight(.semibold))
                        .foregroundStyle(Color.danger)
                }
            }
            Text(question.detail)
                .font(.callout)
                .foregroundStyle(Color.textSecondary)
            ViewThatFits(in: .horizontal) {
                HStack(spacing: Design.Space.s8) {
                    keepButton
                    stopButton
                }
                VStack(alignment: .leading, spacing: Design.Space.s8) {
                    keepButton
                    stopButton
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(Design.Space.s12)
        .elevatedBlock()
        .overlay(
            RoundedRectangle(cornerRadius: Design.Radius.card, style: .continuous)
                .strokeBorder(Color.hairline, lineWidth: 1)
        )
    }

    private var keepButton: some View {
        Button(action: keep) {
            Text(question.keepTitle)
                .quietHitArea()
        }
        .buttonStyle(.bordered)
        .frame(minHeight: Self.buttonHeight)
    }

    private var stopButton: some View {
        Button(role: .destructive, action: stop) {
            Text("Stop Recording")
                .quietHitArea()
        }
        .buttonStyle(.borderedProminent)
        .tint(Color.danger)
        .frame(minHeight: Self.buttonHeight)
    }
}
