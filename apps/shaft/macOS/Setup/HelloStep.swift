import SHAFTKit
import SwiftUI

/// The wizard's last step lists where things are in the app before the setup asks for the instance's welcome
/// (`/setup/hello`) and opens its chat, where the welcome arrives.
struct HelloStepView: View {
    let setup: MacSetup
    let steps: SetupSteps
    let skip: () -> Void
    let retry: () -> Void

    var body: some View {
        let name = setup.state.createdInstance ?? "your instance"
        VStack(alignment: .leading, spacing: Design.Space.s16) {
            Text("Say hello").font(.largeTitle.bold()).foregroundStyle(Color.textPrimary)
            Text("SHAFT tells \(name) who you are, its drive and what it may reach, and asks it to introduce itself. "
                 + "Its welcome arrives in your chat with it, which opens now.")
                .foregroundStyle(Color.textPrimary)
                .fixedSize(horizontal: false, vertical: true)
            nextReply(name)
                .foregroundStyle(Color.textSecondary)
                .fixedSize(horizontal: false, vertical: true)

            VStack(alignment: .leading, spacing: Design.Space.s12) {
                Text("Around the app").font(.headline).foregroundStyle(Color.textPrimary)
                tip("bubble.left.and.bubble.right", "Threads: File → New Thread (⇧⌘N) starts a topic of its own "
                    + "beside the main chat. Chat → Pin Thread keeps one at the top; unpinned ones follow by last update.")
                tip("plus.circle", "The composer's + attaches files, and + → Folder… shares a folder of this Mac "
                    + "with \(name), read-only.")
                tip("mic", "The microphone beside Send dictates into the message (⇧⌘D). Turn voice mode on in the Voice "
                    + "pane of its settings to talk with \(name) (⌥⌘T), on iPhone in CarPlay too.")
                tip("applewatch", "On Apple Watch, SHAFT records in-person meetings, even away from the iPhone. Open it "
                    + "there once and allow the microphone before your first meeting. Turn on Apple Watch without iPhone in Server settings to send messages over iCloud.")
                tip("bell.badge", "Urgent alerts: ask \(name) in chat to tell you at once about something. On your "
                    + "iPhone, leave Time Sensitive Notifications on for SHAFT and allowed in your Focus so they "
                    + "get through.")
                tip("square.on.square", "Documents and pages \(name) links open in tabs (⌘-click: behind, ⌥-click: in a "
                    + "window). Drag a tab onto a side of the page to keep it beside the chat, or onto the sidebar to pin it "
                    + "there. ⌘T finds anything by name.")
                tip("gearshape", "Settings for \(name), in the chat header's menu: Access grants more (folders, the "
                    + "whole mailbox, Reminders, Shortcuts), and Model → Usage shows what its model used and, "
                    + "where the provider reports it, how much of your plan or credit is used.")
                tip("textformat.size", "SHAFT → Settings (⌘,) → Appearance sets the theme, text size, typeface and "
                    + "reading width.")
                tip("sparkles", "What's new, at the foot of the sidebar, lists what the recent releases changed.")
            }
            .padding(Design.Space.s16)
            .frame(maxWidth: .infinity, alignment: .leading)
            .elevatedBlock()

            if let failure = steps.greeting.failure {
                SetupFailure(message: failure, retry: retry)
                Button("Open SHAFT without the welcome", action: skip)
                    .buttonStyle(.plain)
                    .foregroundStyle(Color.brand)
            }
        }
    }

    private func nextReply(_ name: String) -> Text {
        switch AloneChoice(autonomy: setup.state.autonomy) {
        case .own:
            Text("Answer it: once it has replied to your answer, \(name) works on its own.")
        case .talk:
            Text("Answer it whenever you like: \(name) stays paused, answering when you write.")
        case .messages:
            Text("Once it has replied to your answer, \(name) can wake when another instance writes.",
                 tableName: "MessageWake")
        }
    }

    private func tip(_ symbol: String, _ text: String) -> some View {
        Label {
            Text(text).foregroundStyle(Color.textPrimary).fixedSize(horizontal: false, vertical: true)
        } icon: {
            Image(systemName: symbol).foregroundStyle(Color.brand)
        }
    }
}
