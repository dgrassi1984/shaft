import Observation
import SHAFTKit

@MainActor
@Observable
final class NotificationSettings {
    private(set) var hours: NotificationHours?
    private(set) var read = ReadState()
    private(set) var saving = false
    private(set) var said: String?
    private(set) var changeError: String?
    private(set) var loadError: String?
    private var draft: (name: String, value: String)?
    @ObservationIgnored private var pending: Task<Void, Never>?

    func value(of setting: SupervisorSetting) -> String {
        if let draft, draft.name == setting.name { return draft.value }
        return setting.value
    }

    func canEdit(_ setting: SupervisorSetting) -> Bool {
        setting.web && setting.env == nil && !saving && loadError == nil && (draft == nil || draft?.name == setting.name)
    }

    func load(_ client: APIClient) async {
        do {
            let answer = try await client.supervisorSettings()
            guard !Task.isCancelled else { return }
            hours = NotificationHours(answer.settings)
            loadError = nil
            read.succeed()
        } catch {
            guard !Task.isCancelled, let failure = APIError.from(error) else { return }
            if failure.status == 404 {
                hours = nil
                loadError = nil
            } else {
                loadError = failure.message
            }
            read.fail(failure)
        }
    }

    @discardableResult
    func change(_ setting: SupervisorSetting, to value: String, using client: APIClient,
                delay: Duration = .zero) -> Task<Void, Never>? {
        guard canEdit(setting), value != self.value(of: setting) else { return nil }
        pending?.cancel()
        pending = nil
        draft = nil
        guard value != setting.value else { return nil }
        draft = (setting.name, value)
        said = nil
        changeError = nil
        let task = Task {
            if delay > .zero {
                do { try await Task.sleep(for: delay) } catch { return }
            }
            guard !Task.isCancelled else { return }
            pending = nil
            saving = true
            defer {
                saving = false
                draft = nil
            }
            do {
                let saved = try await client.setSupervisorSetting(key: setting.name, value: value, saw: setting.inFile)
                hours = NotificationHours(saved.settings)
                said = saved.said
            } catch {
                let failure = APIError.from(error)
                changeError = failure?.message
                if failure?.status == 409 { await load(client) }
            }
        }
        pending = task
        return task
    }
}
