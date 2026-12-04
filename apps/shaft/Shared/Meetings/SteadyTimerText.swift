import SwiftUI

/// Reserves room for the hour digit so the timer keeps its width through 9:59:59.
struct SteadyTimerText: View {
    let since: Date

    var body: some View {
        ZStack(alignment: .leading) {
            Text(verbatim: "0:00:00").monospacedDigit().hidden()
            Text(since, style: .timer).monospacedDigit()
        }
    }
}
