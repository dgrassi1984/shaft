import Foundation

/// Whether `condition` comes to hold. It returns as soon as it does, so the limit is only for one that never will: a
/// busy Mac took longer than two seconds to reach the disk or the stub server (2026-12-18). Between looks it sleeps, as
/// a loop of yields kept the main actor and the cache's queue busy with the looking itself.
@MainActor
func eventually(within limit: Duration = .seconds(60), _ condition: @MainActor () async -> Bool) async -> Bool {
    let end = ContinuousClock.now.advanced(by: limit)
    while !(await condition()) {
        guard ContinuousClock.now < end, (try? await Task.sleep(for: .milliseconds(5))) != nil else { return false }
    }
    return true
}
