import SwiftUI

/// Settings → Meetings (Mac): whether SHAFT suggests recording a meeting (`MeetingPrompter`), both off until
/// turned on, and how a recording ends (`MeetingEndSettings`).
struct MeetingsSettingsPane: View {
    @AppStorage(MeetingPrompter.calendarKey) private var calendar = false
    @AppStorage(MeetingPrompter.callsKey) private var calls = false

    var body: some View {
        Group {
            Section {
                Toggle("Before calendar meetings", isOn: $calendar)
                Toggle("When a call starts", isOn: $calls)
            } header: {
                Text("Suggest recording")
            } footer: {
                VStack(alignment: .leading, spacing: 6) {
                    Text("A small window offers to record a meeting with other people on your Google calendars a minute before it starts, as SHAFT's server reads them.")
                    Text("It also offers when Zoom, Teams, Webex, FaceTime, Slack or a browser has used the microphone for a few seconds (a browser for half a minute). SHAFT only notes which app holds the microphone, never what it hears.")
                    Text("Each meeting and each call is suggested once, and nothing starts until you click Record.")
                }
                .foregroundStyle(Color.textSecondary)
            }
            MeetingEndSettings()
        }
        .settingsForm()
    }
}
