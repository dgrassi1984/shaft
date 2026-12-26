import SHAFTKit
import Testing

@MainActor
struct AccountSetupTests {
    @Test func googleSuggestsAnUnusedAliasUntilItIsEdited() {
        let model = AddGoogleAccountModel(aliases: ["wisp-work", "wisp-work-2"])
        model.address = " Wisp.Work@example.com "
        #expect(model.email == "Wisp.Work@example.com")
        #expect(model.validAddress)
        #expect(model.alias == "wisp-work-3")
        #expect(model.validAlias)

        model.editAlias("work")
        model.address = "wisp@example.com"
        #expect(model.alias == "work")
        #expect(model.validAlias)
        model.editAlias("clients")
        #expect(!model.validAlias)
        model.editAlias("wisp-work")
        #expect(!model.validAlias)
        model.editAlias("Bad Name")
        #expect(!model.validAlias)
        model.address = "wisp@@example.com"
        #expect(!model.validAddress)
    }

    @Test func googleAliasSuggestionsFitTheServerRules() {
        let long = String(repeating: "a", count: 40)
        #expect(AddGoogleAccountModel.suggestion(for: long, used: [String(long.prefix(31))])
                == String(long.prefix(29)) + "-2")
        #expect(AddGoogleAccountModel.suggestion(for: "clients@example.com", used: []) == "clients-2")
        #expect(AddGoogleAccountModel.suggestion(for: "123@example.com", used: []) == "account")
    }

    @Test func telegramAccessDescribesEachSetupState() {
        var status = TelegramStatus(instance: "wisp", token: false, paired: false, service: false)
        #expect(TelegramSetup.summary(status) == "Telegram is not set up.")
        status.token = true
        status.bot = "wisp_bot"
        #expect(TelegramSetup.summary(status) == "The bot is saved. Your Telegram account is not paired.")
        status.paired = true
        #expect(TelegramSetup.summary(status) == "The Telegram service is not running.")
        status.service = true
        #expect(TelegramSetup.summary(status) == "Ready as @wisp_bot.")
    }
}
