import SHAFTKit
import SwiftUI

/// Settings → Meetings: how a recording ends by itself (`MeetingEndWatch`). Only the Mac hears calls, so only it offers
/// to stop with them. Read at every sample: a change counts for the recording under way too.
struct MeetingEndSettings: View {
    @AppStorage(MeetingEndRules.callEndKey) private var callEnds = true
    @AppStorage(MeetingEndRules.silenceKey) private var silence = true
    @AppStorage(MeetingEndRules.longestKey) private var longest = MeetingEndRules.defaultLongestHours

    var body: some View {
        Section {
            #if os(macOS)
            Toggle("Stop when the call ends", isOn: $callEnds)
            #endif
            Toggle("Ask after ten minutes of silence", isOn: $silence)
            Picker("Longest recording", selection: $longest) {
                ForEach(MeetingEndRules.longestChoices, id: \.self) { Text(MeetingEndRules.longestTitle($0)).tag($0) }
            }
        } header: {
            Text("End of a recording")
        } footer: {
            VStack(alignment: .leading, spacing: 6) {
                #if os(macOS)
                Text("When the call app closes the call, SHAFT says so and saves the recording a minute later, unless the call comes back or you keep recording. If it can't tell, it asks and goes on recording.")
                #endif
                Text("Silence never stops a recording. Ten minutes before the longest recording is reached you can continue for an hour; otherwise it is saved then.")
            }
            .foregroundStyle(Color.textSecondary)
        }
    }
}
