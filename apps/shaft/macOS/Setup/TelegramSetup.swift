import Foundation
import Observation
import SHAFTKit

/// Saves the bot, starts the service and waits for pairing in the wizard or Access.
@MainActor
@Observable
final class TelegramSetup {
    var status: TelegramStatus?
    var tokenText = ""
    private(set) var code: String?
    private(set) var starting = false
    @ObservationIgnored var serviceWait: Duration = .seconds(60)
    @ObservationIgnored var poll: Duration = .seconds(2)

    init(status: TelegramStatus? = nil) {
        self.status = status
    }

    func stopWaiting() {
        (code, starting) = (nil, false)
    }

    static func summary(_ status: TelegramStatus) -> String {
        if !status.token { return "Telegram is not set up." }
        if !status.paired { return "The bot is saved. Your Telegram account is not paired." }
        if !status.service { return "The Telegram service is not running." }
        return status.bot.map { "Ready as @\($0)." } ?? "Telegram is ready."
    }

    /// Telegram, whole: the bot's token (when none is saved), the Telegram service on (restarted for a new bot, so it
    /// reads it), then, with no account paired yet, a code the operator sends the bot as `/pair <code>`; the row waits
    /// until the pairing lands (asking every `poll`) or the code expires. Cancel stops the wait.
    func apply(to name: String, client: APIClient, current: @escaping @MainActor () -> Bool,
               missingToken: String = "Paste the token @BotFather gave you.") async throws {
        var newBot = false
        if self.status?.token != true {
            let token = tokenText.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !token.isEmpty else { throw FormProblem(missingToken) }
            _ = try await client.setupTelegram(name: name, token: token)
            guard current() else { return }
            if tokenText.trimmingCharacters(in: .whitespacesAndNewlines) == token { tokenText = "" }
            newBot = true
        }
        if newBot || self.status?.service != true {
            _ = try await client.telegramService()
            guard current() else { return }
        }
        // `telegram on` answers before the service has asked Telegram about the bots and recorded itself: wait for it
        // (pairing needs it too, it is what reads the `/pair` message).
        guard var status = try await waitForTelegramService(name, client: client, current: current) else { return }
        if !status.paired {
            try await pairTelegram(name, client: client, current: current)
            guard current() else { return }
            status = try await client.telegramStatus(name)
            guard current() else { return }
            self.status = status
        }
        guard status.ready else {
            throw FormProblem("Telegram is not ready: " + Self.sentence(status.problem ?? (status.paired
                ? "the Telegram service is not running" : "no Telegram account is paired")))
        }
    }

    /// The status once the service runs; nil when the wait was given up (Cancel, the wizard over). After
    /// `serviceWait`, the status route's reason.
    private func waitForTelegramService(_ name: String, client: APIClient,
                                        current: @escaping @MainActor () -> Bool) async throws -> TelegramStatus? {
        starting = true
        defer { if current() { starting = false } }
        let until = ContinuousClock.now + serviceWait
        while true {
            let status = try await client.telegramStatus(name)
            guard current() else { return nil }
            self.status = status
            if status.service { return status }
            guard ContinuousClock.now < until else {
                let why = Self.sentence(status.problem ?? "it has not recorded that it runs")
                throw FormProblem("The Telegram service did not start: \(why) Try again.")
            }
            try await Task.sleep(for: poll)
            guard current() else { return nil }
        }
    }

    /// No account paired yet: a code the operator sends the bot, then the wait until the pairing lands or it expires.
    private func pairTelegram(_ name: String, client: APIClient, current: @escaping @MainActor () -> Bool) async throws {
        let pairing = try await client.telegramPair(name)
        guard current() else { return }
        self.status = pairing
        guard !pairing.paired, let code = pairing.code else { return }
        self.code = code
        defer { if current() { self.code = nil } }
        let until = ContinuousClock.now + .seconds(60 * (pairing.minutes ?? 10))
        var status = pairing
        while !status.paired {
            try await Task.sleep(for: poll)
            guard current() else { return }
            guard ContinuousClock.now < until else {
                throw FormProblem("The code expired before it reached \(Self.botName(pairing.bot)): Try again for a "
                                  + "new one.")
            }
            status = try await client.telegramStatus(name)
            guard current() else { return }
            self.status = status
        }
    }

    /// The server's words as a sentence: a final period added when they have none.
    static func sentence(_ words: String) -> String {
        words.last?.isPunctuation == true ? words : words + "."
    }

    /// The bot as the operator finds it in Telegram.
    static func botName(_ bot: String?) -> String {
        bot.map { "@" + $0 } ?? "the bot"
    }
}
