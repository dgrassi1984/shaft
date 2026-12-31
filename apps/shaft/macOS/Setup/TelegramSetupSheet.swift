import AppKit
import SHAFTKit
import SwiftUI

struct TelegramSetupSheet: View {
    let local: APIClient
    let instance: String
    @State var setup: TelegramSetup
    @Environment(\.dismiss) private var dismiss
    @State private var work: Task<Void, Never>?
    @State private var error: String?

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s16) {
            Text("Set Up Telegram").font(.largeTitle.bold())
            if setup.status?.ready == true && work == nil {
                if let status = setup.status { Text(TelegramSetup.summary(status)) }
            } else if let code = setup.code {
                TelegramPairingView(code: code, status: setup.status, cancel: cancel)
            } else if work != nil {
                HStack {
                    ProgressView(setup.starting ? "Starting the Telegram service…" : "Saving the bot…")
                        .controlSize(.small)
                    Button("Cancel", action: cancel)
                }
            } else {
                TelegramBotFields(setup: setup)
                if let error { Text(error).foregroundStyle(Color.warning) }
            }
            HStack {
                Spacer()
                if work == nil {
                    if setup.status?.ready == true {
                        Button("Done") { dismiss() }.keyboardShortcut(.defaultAction)
                    } else {
                        Button("Close") { dismiss() }.keyboardShortcut(.cancelAction)
                        Button("Continue", action: start)
                            .keyboardShortcut(.defaultAction)
                    }
                }
            }
        }
        .padding(Design.Space.s24)
        .frame(width: 520)
        .staysThroughQuit()
        .background(Color.canvas)
        .uxScreen("settings.access.setup_telegram")
        .onDisappear(perform: cancel)
    }

    private func start() {
        error = nil
        work = Task {
            do {
                // Pick up a token or pairing that finished after the previous wait was cancelled.
                let current = try await local.telegramStatus(instance)
                try Task.checkCancellation()
                setup.status = current
                try await setup.apply(to: instance, client: local, current: { !Task.isCancelled })
            } catch {
                if !Task.isCancelled {
                    self.error = (error as? FormProblem)?.message ?? APIError.from(error)?.message
                }
            }
            if !Task.isCancelled { work = nil }
        }
    }

    private func cancel() {
        work?.cancel()
        work = nil
        setup.stopWaiting()
    }
}

struct TelegramBotFields: View {
    @Bindable var setup: TelegramSetup

    var body: some View {
        if setup.status?.token == true {
            Text("\(TelegramSetup.botName(setup.status?.bot)) is saved. Continue turns Telegram on and pairs your "
                 + "Telegram account with it.")
                .font(.caption).foregroundStyle(Color.textSecondary)
                .fixedSize(horizontal: false, vertical: true)
        } else {
            VStack(alignment: .leading, spacing: Design.Space.s4) {
                Text("In Telegram, message @BotFather, send /newbot, and paste the token it gives you here. Continue "
                     + "then turns Telegram on and pairs your account with the bot.")
                    .font(.caption).foregroundStyle(Color.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
                SecureField("Bot token", text: $setup.tokenText)
                Link("Open @BotFather", destination: URL(string: "https://t.me/BotFather")!).foregroundStyle(Color.brand)
            }
        }
    }
}

struct TelegramPairingView: View {
    let code: String
    let status: TelegramStatus?
    let cancel: () -> Void

    var body: some View {
        let bot = status?.bot
        let message = "/pair \(code)"
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            Text("From your Telegram account, send \(TelegramSetup.botName(bot)) this message:")
                .foregroundStyle(Color.textPrimary)
                .fixedSize(horizontal: false, vertical: true)
            HStack(spacing: Design.Space.s12) {
                Text(message)
                    .font(.system(.title2, design: .monospaced).weight(.semibold))
                    .foregroundStyle(Color.textPrimary)
                    .textSelection(.enabled)
                Button("Copy") {
                    NSPasteboard.general.clearContents()
                    NSPasteboard.general.setString(message, forType: .string)
                }
            }
            if let bot, let link = URL(string: "https://t.me/\(bot)") {
                Link("Open @\(bot) in Telegram", destination: link).foregroundStyle(Color.brand)
            }
            HStack(spacing: Design.Space.s8) {
                ProgressView().controlSize(.small)
                Text("Waiting for your message… The code lasts \(status?.minutes ?? 10) minutes; only the "
                     + "account that sends it can talk to SHAFT's bots.")
                    .font(.caption).foregroundStyle(Color.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
                Button("Cancel", action: cancel)
            }
        }
        .padding(Design.Space.s12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .elevatedBlock()
    }
}
