import Foundation
import SHAFTKit
import Testing

/// The wizard's steps after Install (macOS/Setup/SetupForms.swift, SetupSteps.swift): the rules the server applies,
/// what each Continue waits for, how the forms become the §18 requests, and the steps' work against a stub server.
/// Nothing here touches the real ~/SHAFT, the Keychain, launchd or a network.
struct SetupFormsTests {
    /// The same table as `core.NAME_RE` (`^[a-z][a-z0-9-]{0,30}$`) and `shaft new`'s refusal of "operator", checked
    /// against the Python rule when it was written (the report of the onboarding task 15).
    @Test func instanceNameValidationMatchesTheServer() {
        let accepted = ["a", "ada", "ledger", "a-1", "x-", "a--b", "k9", "a" + String(repeating: "b", count: 30),
                        "operators", "my-operator"]
        let refused = ["", "operator", "1a", "-a", "Ada", "aDa", "a_b", "a b", "a.b", " a", "a ", "é", "aé",
                       "a" + String(repeating: "b", count: 31), "ada\n", "../x", "a/b"]
        for name in accepted { #expect(InstanceName.problem(name) == nil, "\(name) is refused") }
        for name in refused { #expect(InstanceName.problem(name) != nil, "\(name) is accepted") }
        #expect(InstanceName.problem("operator")?.contains("operator") == true)
    }

    @Test func continueIsDisabledUntilRisksAcknowledged() {
        var context = SetupContinue.Context()
        #expect(!SetupContinue.enabled(.welcome, context))
        context.understood = true
        #expect(SetupContinue.enabled(.welcome, context))
        context.busy = true
        #expect(!SetupContinue.enabled(.welcome, context))
    }

    @Test func driveCardFillsTheEditableText() throws {
        let research = try JSONDecoder().decode(DrivePreset.self, from: Data(#"""
            {"id": "research", "title": "Research partner", "text": "You follow the topics.", "suggests": ["web", "drive"]}
            """#.utf8))
        var state = SetupState()
        state.driveText = "my own words"
        DriveText.choose(research, into: &state)
        #expect(state.drive == "research")
        #expect(state.driveText == "You follow the topics.")
        // The text stays the operator's to edit, and is checked as the server checks it.
        state.driveText += " And report weekly."
        #expect(state.drive == "research")
        #expect(DriveText.problem(state.driveText) == nil)
        #expect(DriveText.problem(String(repeating: "x", count: DriveText.maxLength)) == nil)
        #expect(DriveText.problem(String(repeating: "x", count: DriveText.maxLength + 1)) != nil)
        #expect(DriveText.problem(" \n") != nil)
        #expect(DriveText.suggests(research) == "Suggests web search and Drive")
    }

    @Test func providerFormMapsToTheRequest() throws {
        // OpenRouter and Codex: the provider alone; the key never goes in the request.
        var form = ProviderForm(kind: .openrouter, key: " sk-or-1 ")
        #expect(try form.request().get() == ProviderRequest(provider: "openrouter"))
        #expect(form.secret?.name == "OPENROUTER_API_KEY")
        #expect(form.secret?.value == "sk-or-1")
        form.kind = .codex
        #expect(try form.request().get() == ProviderRequest(provider: "codex"))
        #expect(form.secret == nil)

        // Custom: URL, model and prices (0 allowed); a judge only with its prices; vision only when ticked.
        form = ProviderForm(kind: .custom, key: "", baseURL: " https://host/v1 ", model: "big", priceIn: "0",
                            priceOut: "1.5")
        #expect(try form.request().get() == ProviderRequest(provider: "custom", model: "big", baseUrl: "https://host/v1",
                                                            priceIn: 0, priceOut: 1.5))
        #expect(form.secret == nil)                           // nothing typed: the saved key stays
        form.readsImages = true
        form.judgeModel = "small"
        #expect(throws: FormProblem.self) { try form.request().get() }     // a judge without its prices
        form.judgePriceIn = "0.25"
        form.judgePriceOut = "1"
        #expect(try form.request().get() == ProviderRequest(
            provider: "custom", model: "big", judgeModel: "small", baseUrl: "https://host/v1", priceIn: 0, priceOut: 1.5,
            judgePriceIn: 0.25, judgePriceOut: 1, vision: true))
        for broken in [ProviderForm(kind: .custom, baseURL: "host/v1", model: "m", priceIn: "1", priceOut: "1"),
                       ProviderForm(kind: .custom, baseURL: "ftp://host", model: "m", priceIn: "1", priceOut: "1"),
                       ProviderForm(kind: .custom, baseURL: "https://host/v1", model: " ", priceIn: "1", priceOut: "1"),
                       ProviderForm(kind: .custom, baseURL: "https://host/v1", model: "m", priceIn: "", priceOut: "1"),
                       ProviderForm(kind: .custom, baseURL: "https://host/v1", model: "m", priceIn: "-1", priceOut: "1"),
                       ProviderForm(kind: .custom, baseURL: "https://host/v1", model: "m", priceIn: "1", priceOut: "nan")] {
            #expect(throws: FormProblem.self, "\(broken)") { try broken.request().get() }
        }
        form.key = "sk-custom"
        #expect(form.secret?.name == "SHAFT_CUSTOM_API_KEY")
    }

    @Test func modelContinuesOnlyAfterATestThatPassedForWhatIsSavedNow() {
        let openrouter = ProviderRequest(provider: "openrouter")
        var context = SetupContinue.Context(saved: openrouter, checked: openrouter, checkPassed: true, current: openrouter)
        #expect(SetupContinue.enabled(.model, context))
        context.checkPassed = false                           // a model failed its check
        #expect(!SetupContinue.enabled(.model, context))
        context.checkPassed = true
        context.current = ProviderRequest(provider: "codex")  // another card picked since
        #expect(!SetupContinue.enabled(.model, context))
        context.current = openrouter
        context.checked = nil                                 // saved, not tested
        #expect(!SetupContinue.enabled(.model, context))
        context.checked = ProviderRequest(provider: "custom", model: "m")   // tested before the last save
        #expect(!SetupContinue.enabled(.model, context))
    }

    @Test func instanceContinuesWithValidFieldsOrOnceCreated() {
        var state = SetupState()
        state.instanceName = "ledger"
        state.operatorName = "Ada"
        state.model = "openrouter/x/y"
        state.driveText = "Keep the ledgers."
        var context = SetupContinue.Context(state: state)
        #expect(SetupContinue.enabled(.instance, context))
        let breaks: [(inout SetupState) -> Void] = [{ $0.instanceName = "Ledger" }, { $0.instanceName = "operator" },
                                                    { $0.operatorName = "" }, { $0.operatorName = "A\nB" },
                                                    { $0.model = "" }, { $0.driveText = "" }]
        for broken in breaks {
            var bad = state
            broken(&bad)
            #expect(!SetupContinue.enabled(.instance, SetupContinue.Context(state: bad)))
        }
        // Created: Continue only moves on, whatever the fields say now; the later steps need it.
        var created = SetupState()
        #expect(!SetupContinue.enabled(.access, SetupContinue.Context(state: created)))
        #expect(!SetupContinue.enabled(.hello, SetupContinue.Context(state: created)))
        created.createdInstance = "ledger"
        context = SetupContinue.Context(state: created)
        #expect(SetupContinue.enabled(.instance, context))
        #expect(!SetupContinue.enabled(.access, context))     // Access also waits for its read (fix round 1 of task 16)
        context.accessReady = true
        #expect(SetupContinue.enabled(.access, context))
        #expect(SetupContinue.enabled(.hello, context))
        context.capText = "4.5"
        #expect(SetupContinue.enabled(.alone, context))
        context.capText = "four"
        #expect(!SetupContinue.enabled(.alone, context))
        context.capText = ""                                  // the default
        #expect(SetupContinue.enabled(.alone, context))
        context.busy = true
        #expect(!SetupContinue.enabled(.hello, context))
    }

    @Test func theAloneChoiceMapsToWhatTheFirstReplyDoes() throws {
        #expect(AloneChoice(autonomy: "own").then == "resume")
        #expect(AloneChoice(autonomy: "talk").then == "stay")
        #expect(AloneChoice(autonomy: SetupState().autonomy) == .own)    // the default: on its own
        #expect(AloneChoice.own.title(minutes: nil) == "On its own, every 2 h")
        #expect(AloneChoice.own.title(minutes: 90) == "On its own, every 90 min")
        #expect(AloneChoice.talk.title(minutes: 120) == "Only when I talk to it")
        #expect(try Budget.cloudCap("").get() == nil)
        #expect(try Budget.cloudCap(" 8 ").get() == 8)
        #expect(Budget.text(8) == "8")
        #expect(Budget.text(2.5) == "2.5")
        #expect(Budget.text(nil) == "")
        #expect(Budget.text(1e20) == "100000000000000000000")   // past Int.max: no trap (fix round 1)
        #expect(Budget.text(0.1) == "0.1")
        // As core.limit_value: a positive amount, to the cent; 0 is refused (empty is the default).
        if case .success = Budget.cloudCap("0") { Issue.record("0 is not a budget the server takes") }
        if case .success = Budget.cloudCap("0.001") { Issue.record("rounds to 0 on the server") }
        #expect(try Budget.cloudCap("0.01").get() == 0.01)
    }

    @Test func aCodexLoginURLLineOpensOnlyAWebPage() {
        #expect(CodexLogin.url(in: #"{"url": "https://auth.openai.com/authorize?x=1"}"#)?.host() == "auth.openai.com")
        #expect(CodexLogin.url(in: #"{"step": "login", "ok": true}"#) == nil)
        #expect(CodexLogin.url(in: #"{"url": "file:///etc/passwd"}"#) == nil)
        #expect(CodexLogin.url(in: "Open https://auth.openai.com in your browser") == nil)
    }
}

/// SetupSteps against a stub of the server's §18 routes: what is sent, in which order, and what the wizard keeps.
@MainActor
struct SetupStepsTests {
    @MainActor
    final class Fixture {
        let root = FileManager.default.temporaryDirectory.appending(path: "setup-steps-\(UUID().uuidString)",
                                                                     directoryHint: .isDirectory)
        let suite = "setup-steps-\(UUID().uuidString)"
        let defaults: UserDefaults
        let server: SetupStub
        let setup: MacSetup
        let store: InstancesStore
        let home: URL
        /// The pages the steps asked to open: never the real browser in a test.
        let opened = Opened()

        init(step: SetupWizardStep, runner: any ProcessRunning = NoProcesses(), opensURL: Bool = true,
             loopback: Bool = false, edit: (inout SetupState) -> Void = { _ in }) throws {
            defaults = try #require(UserDefaults(suiteName: suite))
            let states = SetupStateStore(defaults: defaults)
            var state = SetupState()
            state.step = step
            state.operatorName = "Ada"
            edit(&state)
            try states.save(state)
            home = root.appending(path: "home", directoryHint: .isDirectory)
            try FileManager.default.createDirectory(at: home, withIntermediateDirectories: true)
            let home = home, opened = opened
            setup = MacSetup(states: states, configure: { Installer.Configuration(home: home) }, runner: runner,
                             steps: SetupSteps(openURL: { url in
                                 opened.add(url)
                                 return opensURL
                             }))
            server = SetupStub(loopback: loopback, port: loopback ? 8091 : 8090)
            store = InstancesStore(client: APIClient(credential: server.credential, session: server.session),
                                   outbox: try Outbox(directory: root.appending(path: "outbox")),
                                   drafts: DraftStore(directory: root.appending(path: "drafts")))
        }

        deinit {
            try? FileManager.default.removeItem(at: root)
            UserDefaults(suiteName: suite)?.removePersistentDomain(forName: suite)
        }

        func settle() async {
            for _ in 0..<1000 where setup.steps.busy { try? await Task.sleep(for: .milliseconds(5)) }
        }
    }

    @Test func failedBrowserOpenKeepsTheCodexPageAvailable() async throws {
        let runner = LoginRunner(lines: [SetupAccessTests.url], status: nil)
        let f = try Fixture(step: .model, runner: runner, opensURL: false)
        let steps = f.setup.steps
        steps.signInToCodex(installer: try runner.installer(home: f.home))
        defer { steps.cancelSignIn() }
        for _ in 0..<800 where steps.loginOpened == nil { try await Task.sleep(for: .milliseconds(5)) }
        let page = try #require(URL(string: "https://auth.openai.com/codex/device"))
        #expect(steps.loginOpened == false)
        #expect(steps.loginURL == page)
        #expect(f.opened.all == [page])

        steps.openLoginPage()
        #expect(f.opened.all == [page, page])
        #expect(steps.loginOpened == false)
    }

    @Test(arguments: [false, true])
    func optionalClaudeSignInDoesNotSaveOrCheckTheWizardProvider(loopback: Bool) async throws {
        let f = try Fixture(step: .model, loopback: loopback)
        let plan = "/app/v1/plans/claude"
        let login = plan + "/login"
        let local = loopback ? f.server : SetupStub(host: "127.0.0.1")
        f.server.version = .init(200, #"{"api":1,"server":"v0.60.0","local_port":8090,"local_id":"example"}"#)
        let localAnswer: @Sendable (SetupStub.Request) -> SetupStub.Answer = { request in
            switch (request.method, request.path) {
            case ("GET", "/app/v1/local"): .init(200, #"{"local_id":"example"}"#)
            case ("POST", login): .init(200, #"{"url":"https://claude.ai/oauth/authorize?state=example"}"#)
            case ("GET", login): .init(200, #"{"state":"done"}"#)
            case ("GET", plan): .init(200, #"{"login":"ok","long_lived":true}"#)
            default: .init(404, #"{"error":{"code":"not_found","message":"Not found."}}"#)
            }
        }
        local.answer(localAnswer)
        if !loopback {
            f.server.answer { request in
                request.path == plan ? localAnswer(request) : .init(403, #"{"error":{"code":"local_only","message":"Use loopback."}}"#)
            }
        }
        let steps = f.setup.steps
        steps.form = ProviderForm(kind: .codex)
        let signIn = f.store.claudeSignIn
        await signIn.refresh()
        #expect(await signIn.start()?.host() == "claude.ai")
        #expect(!steps.busy)
        // The stub completes on the first poll. Bound the test if a change prevents completion.
        let polling = Task { await signIn.follow() }
        for _ in 0..<200 where signIn.isPolling { try await Task.sleep(for: .milliseconds(5)) }
        polling.cancel()
        await polling.value
        #expect(signIn.plan?.login == .ok)
        if loopback {
            #expect(f.server.requests.map(\.path) == [plan, login, login, login, plan])
        } else {
            #expect(f.server.requests.map(\.path) == [plan, plan])
            #expect(local.requests.map(\.path) == ["/app/v1/local", login, login, login])
            #expect(local.requests.first?.authorization == nil)
            #expect(local.requests.dropFirst().allSatisfy { $0.authorization == "Bearer d-1.s" })
        }
        #expect(try steps.form.request().get() == ProviderRequest(provider: "codex"))
        #expect(steps.saved == nil)
        #expect(steps.checked == nil)
        #expect(!SetupContinue.enabled(.model, SetupContinue.Context(
            saved: steps.saved, checked: steps.checked, checkPassed: steps.check?.ok == true,
            current: try steps.form.request().get())))
    }

    @Test func theKeyGoesFirstAndIsNeverKept() async throws {
        let f = try Fixture(step: .model)
        f.server.answer { request in
            switch request.path {
            case "/app/v1/setup/secret": .init(200, #"{"said": "OPENROUTER_API_KEY saved"}"#)
            case "/app/v1/setup/provider":
                .init(200, #"{"provider": "openrouter", "model": "openrouter/x/y", "changed": [], "covers": ["instances"], "off": [], "not_live": []}"#)
            default: .init(404, #"{"error": {"code": "not_found", "message": "no"}}"#)
            }
        }
        f.setup.steps.form = ProviderForm(kind: .openrouter, key: "sk-or-v1-never-kept")
        f.setup.steps.saveProvider(store: f.store, setup: f.setup)
        await f.settle()
        #expect(f.server.requests.map(\.path) == ["/app/v1/setup/secret", "/app/v1/setup/provider"])
        #expect(f.server.requests[0].json?["value"] as? String == "sk-or-v1-never-kept")
        #expect(f.server.requests[1].json?.keys.sorted() == ["provider"])
        #expect(f.setup.steps.form.key == "")
        #expect(f.setup.state.provider == "openrouter")
        #expect(f.setup.state.model == "openrouter/x/y")
        let kept = String(decoding: try #require(f.defaults.data(forKey: SetupStateStore.key)), as: UTF8.self)
        #expect(!kept.contains("sk-or-v1-never-kept"))
        // Saved, not tested: Continue waits for Test.
        #expect(f.setup.steps.saved == ProviderRequest(provider: "openrouter"))
        #expect(f.setup.steps.check == nil)
    }

    /// Final review C2 (bug on aa5a7b51): the preset was saved but the running API kept the models it started with,
    /// so the welcome failed with 403. Save restarts every service `not_live` names (web last) through the installed
    /// server, waits for the web service to answer again, and only then counts as saved: Test cannot run before.
    @Test func aSaveRestartsTheServicesStillOnTheOldSettingsBeforeTest() async throws {
        let f = try Fixture(step: .model)
        f.server.answer { request in
            switch request.path {
            case "/app/v1/setup/provider":
                .init(200, #"{"provider": "openrouter", "model": "openrouter/x/y", "changed": ["SHAFT_CLOUD_MODELS"], "covers": ["instances"], "off": [], "not_live": ["api", "web"]}"#)
            default: .init(404, #"{"error": {"code": "not_found", "message": "no"}}"#)
            }
        }
        let shaft = LoginRunner(lines: [#"{"ok": true}"#], status: 0)
        let installer = try shaft.installer(home: f.home)
        let probes = Probes()
        f.setup.steps.form = ProviderForm(kind: .openrouter)
        f.setup.steps.reconnectSleep = { _ in }
        f.setup.steps.saveProvider(store: f.store, setup: f.setup, installer: installer,
                                   reachable: { probes.add(); return probes.count >= 2 })
        await f.settle()
        #expect(shaft.ran == [["api", "restart", "--json"], ["web", "restart", "--json"]])
        #expect(probes.count == 2)                                          // waited for the web service
        #expect(f.setup.steps.saving == .idle)
        #expect(f.setup.steps.saved == ProviderRequest(provider: "openrouter"))
        #expect(f.setup.steps.restarting == nil)

        // A refused restart: not saved, the server's words, and Try again restarts again.
        let refusing = LoginRunner(lines: [#"{"ok": false, "error": "wisp is replying in a conversation right now: try again when that reply finishes."}"#],
                                   status: 1)
        f.setup.steps.saveProvider(store: f.store, setup: f.setup, installer: try refusing.installer(home: f.home),
                                   reachable: { true })
        await f.settle()
        #expect(f.setup.steps.saving == .failed("wisp is replying in a conversation right now: try again when that reply finishes."))
        #expect(f.setup.steps.saved == nil)                                 // Test waits for a save that restarted
    }

    /// Final review I1: only the wizard needs a server with the setup routes (api 1); an older one is said, not a 404.
    @Test func theWizardSaysAServerWithoutTheSetupRoutesIsTooOld() async throws {
        let f = try Fixture(step: .model)
        f.server.version = .init(404, #"{"error": {"code": "not_found", "message": "Nothing at /app/v1/version."}}"#)
        f.setup.steps.form = ProviderForm(kind: .openrouter)
        f.setup.steps.saveProvider(store: f.store, setup: f.setup)
        await f.settle()
        #expect(f.setup.steps.saving == .failed("This app needs a newer SHAFT server. Update it from Settings, then Try again."))
        #expect(f.server.requests.isEmpty)                                  // nothing was sent to it
    }

    /// Re-review residual 3: once the operator answered the welcome, Say hello's route is 409 already_answered. The
    /// step is done then: the chat opens and the wizard ends, as after a 200; any other refusal still shows.
    @Test func sayHelloTreatsAnAlreadyAnsweredWelcomeAsDone() async throws {
        let f = try Fixture(step: .hello) { state in state.createdInstance = "ledger" }
        f.server.answer { request in
            request.path == "/app/v1/setup/hello/ledger"
                ? .init(409, #"{"error": {"code": "already_answered", "message": "The welcome is already in your chat with ledger.", "chat": {"id": "web-1", "title": "ledger"}}}"#)
                : .init(404, #"{"error": {"code": "not_found", "message": "no"}}"#)
        }
        let session = SHAFTSession(pairing: PairingStore(store: MemoryCredentialStore()),
                                   outbox: try Outbox(directory: f.root.appending(path: "session-outbox")),
                                   drafts: DraftStore(directory: f.root.appending(path: "session-drafts")))
        var opened: [String] = []
        f.setup.steps.sayHello(store: f.store, setup: f.setup, session: session, open: { opened.append($0) })
        await f.settle()
        #expect(opened == ["ledger"])
        #expect(f.setup.steps.greeting == .idle)

        let g = try Fixture(step: .hello) { state in state.createdInstance = "ledger" }
        g.server.answer { _ in .init(409, #"{"error": {"code": "refused", "message": "ledger has a conversation already"}}"#) }
        opened = []
        g.setup.steps.sayHello(store: g.store, setup: g.setup, session: session, open: { opened.append($0) })
        await g.settle()
        #expect(opened.isEmpty)
        #expect(g.setup.steps.greeting == .failed("ledger has a conversation already"))
    }

    @Test func leavingYourInstanceCreatesItOnceThenOnlyMovesOn() async throws {
        let f = try Fixture(step: .instance) { state in
            state.instanceName = "ledger"
            state.model = "openrouter/x/y"
            state.driveText = "Keep the ledgers."
        }
        f.server.answer { request in
            request.path == "/app/v1/setup/instance"
                ? .init(200, #"{"instance": "ledger", "done": ["new", "config", "drive"], "paused": true}"#)
                : .init(404, #"{"error": {"code": "not_found", "message": "no"}}"#)
        }
        f.setup.steps.createInstance(store: f.store, setup: f.setup)
        await f.settle()
        let made = f.server.requests.filter { $0.path == "/app/v1/setup/instance" }
        #expect(made.count == 1)
        #expect(made.first?.json as? [String: String] == ["name": "ledger", "operator": "Ada", "model": "openrouter/x/y",
                                                         "drive": "Keep the ledgers.", "autonomy": "own"])
        #expect(f.setup.state.createdInstance == "ledger")
        #expect(f.setup.state.step == .access)
        f.setup.go(to: .instance)                              // Back, then Continue again
        f.setup.steps.createInstance(store: f.store, setup: f.setup)
        await f.settle()
        #expect(f.server.requests.filter { $0.path == "/app/v1/setup/instance" }.count == 1)
        #expect(f.setup.state.step == .access)
    }

    @Test func addingAnInstancePicksItsModelFromTheServersList() async throws {
        let f = try Fixture(step: .instance) { $0.adding = true }
        let models = #"{"value": "codex/gpt-6.2-sol", "backend": "codex", "choices": [{"model": "codex/gpt-6.2-sol", "label": "x", "backend": "codex", "name": "gpt-6.2-sol"}, {"model": "claudecode/claude-opus-5-5", "label": "y", "backend": "claudecode", "name": "claude-opus-5-5"}], "backends": [{"id": "codex", "label": "ChatGPT plan"}, {"id": "claudecode", "label": "Claude plan"}]}"#
        f.server.answer { request in
            request.path == "/app/v1/setup/models" ? .init(200, models)
                : .init(404, #"{"error": {"code": "not_found", "message": "no"}}"#)
        }
        f.setup.steps.loadModels(store: f.store, setup: f.setup)
        await f.settle()
        #expect(f.setup.steps.models?.choices.count == 2)
        #expect(f.setup.state.model == "codex/gpt-6.2-sol")      // the suggested one, until another is picked
        #expect(f.setup.state.operatorName == "Ada")              // typed already: kept

        // A server from before the route: said as such, not "no".
        let old = try Fixture(step: .instance) { $0.adding = true }
        old.setup.steps.loadModels(store: old.store, setup: old.setup)
        await old.settle()
        #expect(old.setup.steps.loadingModels.failure?.contains("newer SHAFT server") == true)
        #expect(old.setup.state.model.isEmpty)

        // The first-run wizard never asks: its model comes from the Model step.
        let first = try Fixture(step: .instance)
        first.setup.steps.loadModels(store: first.store, setup: first.setup)
        await first.settle()
        #expect(first.server.requests.isEmpty)
    }

    /// Fix round 1: a refusal after `new` left no way on but Continue with the instance half set up. Now its name is
    /// kept, the fields stay editable, and Try again sends the request again (the server finishes it, no second new).
    @Test func aRefusalAfterNewKeepsTheNameAndTryAgainFinishesIt() async throws {
        let f = try Fixture(step: .instance) { state in
            state.instanceName = "ledger"
            state.model = "custom/nope"
            state.driveText = "Keep the ledgers."
        }
        f.server.answer { _ in
            .init(409, #"{"error": {"code": "refused", "message": "refused: LLM_MODEL: no such model", "done": ["new"]}}"#)
        }
        f.setup.steps.createInstance(store: f.store, setup: f.setup)
        await f.settle()
        #expect(f.setup.state.startedInstance == "ledger")
        #expect(f.setup.state.createdInstance == nil)          // not done: Continue does not just move on
        #expect(f.setup.state.step == .instance)
        let said = try #require(f.setup.steps.creating.failure)
        #expect(said.contains("ledger was created"))
        #expect(said.contains("LLM_MODEL: no such model"))
        #expect(said.contains("its drive"))
        #expect(said.contains("Try again"))

        f.setup.edit { $0.model = "custom/real" }              // fixed, then Try again
        f.server.answer { request in
            request.path == "/app/v1/setup/instance"
                ? .init(200, #"{"instance": "ledger", "done": ["new", "config", "drive"], "paused": true}"#)
                : .init(404, #"{"error": {"code": "not_found", "message": "no"}}"#)
        }
        f.setup.steps.createInstance(store: f.store, setup: f.setup)
        await f.settle()
        let posts = f.server.requests.filter { $0.path == "/app/v1/setup/instance" }
        #expect(posts.count == 2)
        #expect(posts.last?.json?["name"] as? String == "ledger")
        #expect(posts.last?.json?["model"] as? String == "custom/real")
        #expect(f.setup.state.createdInstance == "ledger")
        #expect(f.setup.state.startedInstance == nil)
        #expect(f.setup.state.step == .access)
        #expect(f.setup.steps.creating == .idle)
    }

    /// Fix round 1: a passed test stayed valid after a later save (a new key, another provider) failed, and Continue
    /// stayed enabled on a provider nobody had tested.
    @Test func aSaveOrRetestAfterAPassedTestNeedsANewPass() async throws {
        let f = try Fixture(step: .model)
        let provider = #"{"provider": "openrouter", "model": "openrouter/x/y", "changed": [], "covers": ["instances"], "off": [], "not_live": []}"#
        let passed = #"{"provider": "openrouter", "ok": true, "models": [{"ok": true, "model": "openrouter/x/y", "error": null}]}"#
        let failing = Answers(["/app/v1/setup/secret": .init(200, #"{"said": "OPENROUTER_API_KEY saved"}"#),
                               "/app/v1/setup/provider": .init(200, provider),
                               "/app/v1/setup/provider/check": .init(200, passed)])
        f.server.answer { failing.answer($0) }
        func canContinue() -> Bool {
            let steps = f.setup.steps
            return SetupContinue.enabled(.model, SetupContinue.Context(
                saved: steps.saved, checked: steps.checked, checkPassed: steps.check?.ok == true,
                current: try? steps.form.request().get()))
        }
        f.setup.steps.saveProvider(store: f.store, setup: f.setup)
        await f.settle()
        f.setup.steps.test(store: f.store)
        await f.settle()
        #expect(canContinue())

        // A new key that the server refuses: the earlier pass no longer counts.
        failing.set("/app/v1/setup/secret", .init(409, #"{"error": {"code": "refused", "message": "cannot write .env"}}"#))
        f.setup.steps.form.key = "sk-or-new"
        f.setup.steps.saveProvider(store: f.store, setup: f.setup)
        await f.settle()
        #expect(f.setup.steps.saving == .failed("cannot write .env"))
        #expect(f.setup.steps.check == nil)
        #expect(f.setup.steps.saved == nil)
        #expect(!canContinue())

        // Saved again, then a retest the server cannot run: still no pass from before.
        failing.set("/app/v1/setup/secret", .init(200, #"{"said": "OPENROUTER_API_KEY saved"}"#))
        f.setup.steps.saveProvider(store: f.store, setup: f.setup)
        await f.settle()
        f.setup.steps.test(store: f.store)
        await f.settle()
        #expect(canContinue())
        failing.set("/app/v1/setup/provider/check", .init(409, #"{"error": {"code": "refused", "message": "no settings"}}"#))
        f.setup.steps.test(store: f.store)
        await f.settle()
        #expect(f.setup.steps.testing == .failed("no settings"))
        #expect(f.setup.steps.check == nil)
        #expect(!canContinue())
    }

    /// Starting over (or the wizard ending) cancels the creation in flight: nothing it answers is recorded.
    @Test func theWizardStartingOverDuringCreationRecordsNothing() async throws {
        let f = try Fixture(step: .instance) { state in
            state.instanceName = "ledger"
            state.model = "openrouter/x/y"
            state.driveText = "Keep the ledgers."
        }
        let gate = Gate()
        f.server.answer { _ in
            .init(200, #"{"instance": "ledger", "done": ["new", "config", "drive"], "paused": true}"#, hold: { await gate.wait() })
        }
        f.setup.steps.createInstance(store: f.store, setup: f.setup)
        for _ in 0..<400 where f.server.requests.isEmpty { try await Task.sleep(for: .milliseconds(5)) }
        f.setup.steps.reset()
        gate.open()
        try await Task.sleep(for: .milliseconds(100))
        #expect(f.setup.state.createdInstance == nil)
        #expect(f.setup.state.step == .instance)
        #expect(!f.setup.steps.busy)
    }

    /// Closing the window stops the reads, not a creation already sent: the server makes the instance either way, and
    /// a wizard that forgot it would try `new` again and be refused ("already exists").
    @Test func closingTheWindowDuringCreationStillRecordsIt() async throws {
        let f = try Fixture(step: .instance) { state in
            state.instanceName = "ledger"
            state.model = "openrouter/x/y"
            state.driveText = "Keep the ledgers."
        }
        let gate = Gate()
        f.server.answer { _ in
            .init(200, #"{"instance": "ledger", "done": ["new", "config", "drive"], "paused": true}"#,
                  hold: { await gate.wait() })
        }
        f.setup.steps.createInstance(store: f.store, setup: f.setup)
        for _ in 0..<400 where f.server.requests.isEmpty { try await Task.sleep(for: .milliseconds(5)) }
        f.setup.steps.stop()
        gate.open()
        await f.settle()
        #expect(f.setup.state.createdInstance == "ledger")
        #expect(f.setup.state.step == .access)
    }

    @Test func howItWorksAloneSendsTheChoiceThenTheChangedBudget() async throws {
        let f = try Fixture(step: .alone) { state in
            state.createdInstance = "ledger"
            state.autonomy = "talk"
        }
        let settings = Self.settings
        f.server.answer { request in
            switch (request.method, request.path) {
            case ("GET", "/app/v1/settings/ledger"): .init(200, settings)
            case ("POST", "/app/v1/setup/autonomy/ledger"): .init(200, #"{"instance": "ledger", "then": "stay"}"#)
            case ("POST", "/app/v1/settings/ledger"): .init(200, #"{"settings": \#(settings), "applies": "now"}"#)
            default: .init(404, #"{"error": {"code": "not_found", "message": "no"}}"#)
            }
        }
        f.setup.steps.loadSettings(store: f.store, name: "ledger")
        await f.settle()
        let shown = try #require(f.setup.steps.settings)
        f.setup.steps.capText = "4.5"
        f.setup.steps.saveAlone(store: f.store, setup: f.setup)
        await f.settle()
        #expect(f.setup.steps.savingAlone == .idle)
        let posts = f.server.requests.filter { $0.method == "POST" }
        #expect(posts.map(\.path) == ["/app/v1/setup/autonomy/ledger", "/app/v1/settings/ledger"])
        #expect(posts[0].json as? [String: String] == ["then": "stay"])
        #expect(posts[1].json?["field"] as? String == "cloud_cap")
        #expect(posts[1].json?["value"] as? Double == 4.5)
        #expect(shown.cloudCap.value == nil)
        #expect(posts[1].json?["expect"] is NSNull)            // what was shown: no override
        #expect(f.setup.state.step == .hello)
    }

    @Test func anUnchangedBudgetIsNotWrittenAndTheDefaultChoiceResumes() async throws {
        let f = try Fixture(step: .alone) { $0.createdInstance = "ledger" }
        let settings = Self.settings
        f.server.answer { request in
            request.path == "/app/v1/settings/ledger" ? .init(200, settings)
                : .init(200, #"{"instance": "ledger", "then": "resume"}"#)
        }
        f.setup.steps.loadSettings(store: f.store, name: "ledger")
        await f.settle()
        f.setup.steps.saveAlone(store: f.store, setup: f.setup)
        await f.settle()
        let posts = f.server.requests.filter { $0.method == "POST" }
        #expect(posts.map(\.path) == ["/app/v1/setup/autonomy/ledger"])
        #expect(posts.first?.json as? [String: String] == ["then": "resume"])
    }

    @Test func aRefusedChoiceShowsTheServersWordsAndStays() async throws {
        let f = try Fixture(step: .alone) { $0.createdInstance = "ledger" }
        f.server.answer { _ in
            .init(409, #"{"error": {"code": "refused", "message": "ledger is not waiting for its first reply"}}"#)
        }
        f.setup.steps.saveAlone(store: f.store, setup: f.setup)
        await f.settle()
        #expect(f.setup.steps.savingAlone == .failed("ledger is not waiting for its first reply"))
        #expect(f.setup.state.step == .alone)
    }

    @Test func messageWakesSaveBeforeResumeAndGoingBackRestoresTheSchedule() async throws {
        let f = try Fixture(step: .alone) { state in
            state.adding = true
            state.createdInstance = "ledger"
            state.autonomy = "messages"
        }
        let scheduled = Self.messageSettings()
        let noSchedule = Self.messageSettings(minutes: 0)
        let messagesOn = Self.messageSettings(minutes: 0, on: true)
            .replacingOccurrences(of: #""value":null"#, with: #""value":3.25"#)
        let capped = messagesOn.replacingOccurrences(of: #""value":3.25"#, with: #""value":4.5"#)
        let scheduleRestored = Self.messageSettings(on: true)
            .replacingOccurrences(of: #""value":null"#, with: #""value":4.5"#)
        let messagesOff = scheduled.replacingOccurrences(of: #""value":null"#, with: #""value":4.5"#)
        f.server.answer { request in
            if request.method == "GET" { return .init(200, scheduled) }
            if request.path == "/app/v1/setup/autonomy/ledger" {
                return .init(200, #"{"instance":"ledger","then":"resume"}"#)
            }
            let fresh: String
            switch request.json?["field"] as? String {
            case "wake_interval":
                fresh = request.json?["value"] as? Int == 0 ? noSchedule : scheduleRestored
            case "wake_on_messages":
                fresh = request.json?["value"] as? Bool == true ? messagesOn : messagesOff
            case "cloud_cap": fresh = capped
            default: return .init(400, #"{"error":{"code":"bad_request","message":"Unexpected field"}}"#)
            }
            return .init(200, #"{"settings":\#(fresh),"applies":"now"}"#)
        }
        f.setup.steps.loadSettings(store: f.store, name: "ledger")
        await f.settle()
        #expect(AloneChoice.available(adding: true, settings: f.setup.steps.settings).contains(.messages))
        #expect(!AloneChoice.available(adding: false, settings: f.setup.steps.settings).contains(.messages))
        f.setup.steps.capText = "4.5"
        f.setup.steps.saveAlone(store: f.store, setup: f.setup)
        await f.settle()
        let posts = f.server.requests.filter { $0.method == "POST" }
        #expect(posts.map(\.path) == Array(repeating: "/app/v1/settings/ledger", count: 3) + ["/app/v1/setup/autonomy/ledger"])
        #expect(try posts.map { try JSONDecoder().decode([String: SettingValue].self, from: $0.body) } == [
            ["field": .string("wake_interval"), "expect": .int(120), "value": .int(0)],
            ["field": .string("wake_on_messages"), "expect": .bool(false), "value": .bool(true)],
            ["field": .string("cloud_cap"), "expect": .double(3.25), "value": .double(4.5)],
            ["then": .string("resume")]
        ])
        #expect(f.setup.state.step == .hello)

        f.setup.go(to: .alone)
        f.setup.steps.saveAlone(store: f.store, setup: f.setup)
        await f.settle()
        let repeated = f.server.requests.filter { $0.method == "POST" }.dropFirst(posts.count)
        #expect(repeated.map(\.path) == ["/app/v1/setup/autonomy/ledger"])

        f.setup.go(to: .alone)
        f.setup.edit { $0.autonomy = "own" }
        f.setup.steps.saveAlone(store: f.store, setup: f.setup)
        await f.settle()
        let restored = f.server.requests.filter { $0.method == "POST" }.dropFirst(posts.count + repeated.count)
        #expect(restored.map(\.path) == ["/app/v1/settings/ledger", "/app/v1/settings/ledger", "/app/v1/setup/autonomy/ledger"])
        #expect(try restored.map { try JSONDecoder().decode([String: SettingValue].self, from: $0.body) } == [
            ["field": .string("wake_interval"), "expect": .int(0), "value": .int(120)],
            ["field": .string("wake_on_messages"), "expect": .bool(true), "value": .bool(false)],
            ["then": .string("resume")]
        ])
        #expect(f.setup.state.step == .hello)
    }

    @Test func goingBackFromMessagesToTalkRestoresTheScheduleToo() async throws {
        let f = try Fixture(step: .alone) { state in
            state.adding = true
            state.createdInstance = "ledger"
            state.autonomy = "talk"
        }
        let messagesOn = Self.messageSettings(minutes: 0, on: true)
        let scheduleRestored = Self.messageSettings(on: true)
        let messagesOff = Self.messageSettings()
        f.server.answer { request in
            if request.method == "GET" { return .init(200, messagesOn) }
            if request.path == "/app/v1/setup/autonomy/ledger" {
                return .init(200, #"{"instance":"ledger","then":"stay"}"#)
            }
            let fresh = request.json?["field"] as? String == "wake_interval" ? scheduleRestored : messagesOff
            return .init(200, #"{"settings":\#(fresh),"applies":"now"}"#)
        }
        f.setup.steps.loadSettings(store: f.store, name: "ledger")
        await f.settle()
        f.setup.steps.saveAlone(store: f.store, setup: f.setup)
        await f.settle()
        let posts = f.server.requests.filter { $0.method == "POST" }
        #expect(try posts.map { try JSONDecoder().decode([String: SettingValue].self, from: $0.body) } == [
            ["field": .string("wake_interval"), "expect": .int(0), "value": .int(120)],
            ["field": .string("wake_on_messages"), "expect": .bool(true), "value": .bool(false)],
            ["then": .string("stay")]
        ])
        #expect(f.setup.state.step == .hello)
    }

    @Test func aFailedMessageWakeSaveLeavesTheWizardOnAlone() async throws {
        let f = try Fixture(step: .alone) { state in
            state.adding = true
            state.createdInstance = "ledger"
            state.autonomy = "messages"
        }
        let scheduled = Self.messageSettings()
        let noSchedule = Self.messageSettings(minutes: 0)
        f.server.answer { request in
            if request.method == "GET" { return .init(200, scheduled) }
            if request.json?["field"] as? String == "wake_interval" {
                return .init(200, #"{"settings":\#(noSchedule),"applies":"now"}"#)
            }
            return .init(409, #"{"error":{"code":"refused","message":"Could not save message wakes."}}"#)
        }
        f.setup.steps.loadSettings(store: f.store, name: "ledger")
        await f.settle()
        f.setup.steps.saveAlone(store: f.store, setup: f.setup)
        await f.settle()
        #expect(f.server.requests.filter { $0.method == "POST" }.map(\.path) ==
                ["/app/v1/settings/ledger", "/app/v1/settings/ledger"])
        #expect(f.setup.steps.settings?.wakeInterval.value == 0)
        #expect(f.setup.steps.savingAlone == .failed("Could not save message wakes."))
        #expect(f.setup.state.step == .alone)
    }

    @Test func anOlderServerHidesTheMessageChoiceAndFallsBackToTalk() async throws {
        let f = try Fixture(step: .alone) { state in
            state.adding = true
            state.createdInstance = "ledger"
            state.autonomy = "messages"
        }
        let newer = Self.messageSettings(minutes: 0, on: true)
        f.server.answer { _ in .init(200, newer) }
        f.setup.steps.loadSettings(store: f.store, name: "ledger")
        await f.settle()
        #expect(f.setup.steps.aloneChoice(f.setup.state) == .messages)
        let settings = Self.settings
        f.server.answer { request in
            request.method == "GET" ? .init(200, settings) : .init(200, #"{"instance":"ledger","then":"stay"}"#)
        }
        f.setup.steps.loadSettings(store: f.store, name: "ledger", reload: true)
        await f.settle()
        #expect(AloneChoice.available(adding: true, settings: f.setup.steps.settings) == [.talk, .own])
        #expect(f.setup.steps.aloneChoice(f.setup.state) == .talk)
        f.setup.steps.saveAlone(store: f.store, setup: f.setup)
        await f.settle()
        let posts = f.server.requests.filter { $0.method == "POST" }
        #expect(posts.map(\.path) == ["/app/v1/setup/autonomy/ledger"])
        #expect(posts.first?.json as? [String: String] == ["then": "stay"])
        #expect(f.setup.state.autonomy == "talk")
        #expect(f.setup.state.step == .hello)
    }

    private static func messageSettings(minutes: Int = 120, on: Bool = false) -> String {
        settings.replacingOccurrences(of: #""wake_interval":{"value":120,"effective":120}"#, with:
            #""wake_interval":{"value":\#(minutes),"effective":\#(minutes)},"wake_on_messages":{"value":\#(on),"min_minutes":5,"per_day":20}"#)
    }

    /// `GET /settings/ledger` (docs/app-api.md §15.1): no cloud-cap override.
    static let settings = #"""
    {"instance":"ledger","paused":true,
     "model":{"value":"openrouter/x/y","choices":[{"model":"openrouter/x/y","label":"openrouter/x/y (cloud)"}]},
     "effort":{"value":"medium","choices":["low","medium","high"]},
     "wake_interval":{"value":120,"effective":120},
     "cloud_cap":{"value":null,"spent_today":0.0},
     "channel":{"value":"auto","choices":["auto","web","telegram"]},
     "operator_name":{"value":"Ada"},
     "voice_mode":{"value":"off","choices":["on","off"]},
     "voice_effort":{"value":"","choices":["","low","medium","high"]}}
    """#
}

/// Answers by path that a test changes as it goes.
final class Answers: @unchecked Sendable {
    private let lock = NSLock()
    private var byPath: [String: SetupStub.Answer]
    init(_ byPath: [String: SetupStub.Answer]) { self.byPath = byPath }
    func set(_ path: String, _ answer: SetupStub.Answer) { lock.withLock { byPath[path] = answer } }
    func answer(_ request: SetupStub.Request) -> SetupStub.Answer {
        lock.withLock { byPath[request.path] } ?? .init(404, #"{"error": {"code": "not_found", "message": "no"}}"#)
    }
}

/// A one-shot gate a held answer waits on.
final class Gate: @unchecked Sendable {
    private let lock = NSLock()
    private var opened = false
    private var waiting: [CheckedContinuation<Void, Never>] = []

    func wait() async {
        await withCheckedContinuation { (continuation: CheckedContinuation<Void, Never>) in
            let now = lock.withLock { () -> Bool in
                if opened { return true }
                waiting.append(continuation)
                return false
            }
            if now { continuation.resume() }
        }
    }

    func open() {
        let resumed = lock.withLock { () -> [CheckedContinuation<Void, Never>] in
            opened = true
            defer { waiting = [] }
            return waiting
        }
        for continuation in resumed { continuation.resume() }
    }
}

/// The URLs a test's steps opened.
final class Opened: @unchecked Sendable {
    private let lock = NSLock()
    private var urls: [URL] = []
    func add(_ url: URL) { lock.withLock { urls.append(url) } }
    var all: [URL] { lock.withLock { urls } }
}

/// No command runs in these tests.
struct NoProcesses: ProcessRunning {
    struct Ran: Error {}
    func run(_ exe: URL, _ args: [String], env: [String: String], stdin: Data?,
             onLine: (@Sendable (String) -> Void)?) async throws -> ProcessResult {
        throw Ran()
    }
}

/// A server stand-in behind `URLProtocol`, its own host per test: the requests it saw and what it answers.
/// How many times the wizard asked whether the web service answers.
final class Probes: @unchecked Sendable {
    private let lock = NSLock()
    private var n = 0
    var count: Int { lock.withLock { n } }
    func add() { lock.withLock { n += 1 } }
}

final class SetupStub: @unchecked Sendable {
    struct Request: Sendable {
        let method: String
        let path: String
        let body: Data
        /// The Authorization header and the port asked, for the tests that check where a bearer goes.
        var authorization: String? = nil
        var port: Int? = nil
        var json: [String: Any]? { (try? JSONSerialization.jsonObject(with: body)) as? [String: Any] }
    }

    struct Answer: Sendable {
        var status: Int
        var body: String
        var hold: (@Sendable () async -> Void)?
        init(_ status: Int, _ body: String, hold: (@Sendable () async -> Void)? = nil) {
            self.status = status
            self.body = body
            self.hold = hold
        }
    }

    private static let registry = NSLock()
    nonisolated(unsafe) private static var servers: [String: SetupStub] = [:]
    let host: String
    private let port: Int
    private var registryKey: String { host == "localhost" ? "\(host):\(port)" : host }
    private let lock = NSLock()
    private var log: [Request] = []
    private var handler: @Sendable (Request) -> Answer = { _ in Answer(404, #"{"error": {"code": "not_found", "message": "no"}}"#) }

    init(loopback: Bool = false, host: String? = nil, port: Int = 8090) {
        self.host = host ?? (loopback ? "localhost" : "setup-\(UUID().uuidString.lowercased()).test")
        self.port = port
        Self.registry.withLock { Self.servers[registryKey] = self }
    }
    // No deinit that takes `registry`: a stub that replaces another at the same host frees it with the lock held.

    var credential: ServerCredential {
        ServerCredential(baseURL: URL(string: "http://\(host):\(port)")!, device: "d-1", secret: "s", name: "mac-app",
                         login: "local@mac")
    }

    var session: URLSession {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [SetupStubProtocol.self]
        return URLSession(configuration: configuration)
    }

    var requests: [Request] { lock.withLock { log } }

    func answer(_ handler: @escaping @Sendable (Request) -> Answer) { lock.withLock { self.handler = handler } }

    fileprivate static func server(for url: URL?) -> SetupStub? {
        guard let url, let host = url.host else { return nil }
        let key = host == "localhost" ? "\(host):\(url.port ?? 80)" : host
        return registry.withLock { servers[key] }
    }

    /// `GET /app/v1/version`, answered here and not logged: a server with the setup routes (api 1), which the wizard
    /// asks once (SetupSteps.requireSetupServer). Set to another answer to stand for an older server.
    var version: Answer {
        get { lock.withLock { _version } }
        set { lock.withLock { _version = newValue } }
    }
    private var _version = Answer(200, #"{"server": "v0.60.0", "api": 1}"#)

    fileprivate func handle(_ request: Request) -> Answer {
        if request.path == "/app/v1/version" { return version }
        let handler = lock.withLock {
            log.append(request)
            return self.handler
        }
        return handler(request)
    }
}

final class SetupStubProtocol: URLProtocol, @unchecked Sendable {
    override class func canInit(with request: URLRequest) -> Bool { SetupStub.server(for: request.url) != nil }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        guard let url = request.url, let server = SetupStub.server(for: url) else {
            client?.urlProtocol(self, didFailWithError: URLError(.cannotFindHost))
            return
        }
        var body = request.httpBody ?? Data()
        if body.isEmpty, let stream = request.httpBodyStream {
            stream.open()
            var buffer = [UInt8](repeating: 0, count: 64 * 1024)
            while stream.hasBytesAvailable {
                let count = stream.read(&buffer, maxLength: buffer.count)
                if count <= 0 { break }
                body.append(buffer, count: count)
            }
            stream.close()
        }
        let answer = server.handle(.init(method: request.httpMethod ?? "GET", path: url.path, body: body,
                                         authorization: request.value(forHTTPHeaderField: "Authorization"),
                                         port: url.port))
        nonisolated(unsafe) let stub = self
        Task {
            await answer.hold?()
            let http = HTTPURLResponse(url: url, statusCode: answer.status, httpVersion: "HTTP/1.1",
                                       headerFields: ["Content-Type": "application/json"])!
            stub.client?.urlProtocol(stub, didReceive: http, cacheStoragePolicy: .notAllowed)
            stub.client?.urlProtocol(stub, didLoad: Data(answer.body.utf8))
            stub.client?.urlProtocolDidFinishLoading(stub)
        }
    }

    override func stopLoading() {}
}
