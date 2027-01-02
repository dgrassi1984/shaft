import AppKit
import SHAFTKit
import SwiftUI

/// The wizard's Access step: what the new instance may reach beyond its own folder, every row optional. "Your Mac" (a
/// folder you choose, the real browser), "You" (reminders, your location) and "Elsewhere" (web search through a
/// ScrapeBadger key, a Telegram bot); the rows the chosen drive suggests come ticked, tagged "suggested". Telegram is whole: the bot's token, the service on,
/// and your account paired with the code shown here. Continue applies the ticked rows in order and stops
/// at the first failure with its real words and Try again (SetupSteps.applyAccess); "Skip all", in the footer, goes on
/// granting nothing. "Google" ticks what may be read there (mail labels, calendars, Drive, Chat) and "Set up Google…"
/// opens the guided setup that grants them (GoogleSetupSheet); a ticked Google row still off stops Continue, saying so.
struct AccessStepView: View {
    let setup: MacSetup
    let session: SHAFTSession
    @Bindable var steps: SetupSteps
    @State private var messengerCheck = 0
    @State private var messengerError: String?
    @State private var appleRemindersCheck = 0
    @State private var appleRemindersError: String?
    @State private var pendingWritableFolder: String?
    @State private var settingUpGoogle = false
    @State private var addingKey = false
    @State private var keysStore: InstanceKeysStore?
    @State private var sshStore: InstanceSSHStore?
    @State private var sshSheet: InstanceSSHSheetTarget?

    static let scrapeBadger = URL(string: "https://scrapebadger.com")!

    var body: some View {
        let name = setup.state.createdInstance ?? "your instance"
        VStack(alignment: .leading, spacing: Design.Space.s16) {
            Text("Access").font(.largeTitle.bold()).foregroundStyle(Color.textPrimary)
            Text("What \(name) may reach beyond its own folder. Everything here is optional: the rows your drive "
                 + "suggests are ticked, and you can grant more, or take it back, at any time.")
                .foregroundStyle(Color.textPrimary)
                .fixedSize(horizontal: false, vertical: true)
            Label("Anything \(name) reads can leave your Mac.", systemImage: "exclamationmark.triangle")
                .foregroundStyle(Color.warning)
                .fixedSize(horizontal: false, vertical: true)
            if steps.loadingAccess.running {
                ProgressView().controlSize(.small)
            }
            if let failure = steps.loadingAccess.failure {
                SetupFailure(message: failure, retry: prepare)
            }

            group("Your Mac") {
                row(.folder, detail: "\(name) gets read-only access by default and sees it as shared/<name>/. "
                    + "Share more later from the composer's + → Folder…") { folder }
                row(.browser, detail: "Chromium, shared by every instance, used from inside its run tool. The first "
                    + "install downloads it: a few minutes.") { browser }
                if let apps = steps.access?.messengers, let client = session.store?.client,
                   let instance = setup.state.createdInstance {
                    row(.messengers, detail: "\(name) can read the Signal and WhatsApp conversations you grant. "
                        + "It never sends messages or marks them as read.") {
                        messengerRows(apps, client: client, instance: instance)
                    }
                }
                if steps.access?.printing != nil {
                    row(.printers, detail: "\(name) can print a file of its folder on the printers you choose when "
                        + "you ask it to: PDFs, pictures and text.") { printerRows }
                }
            }
            group("You") {
                if AccessRow.askFirst.isAvailable(in: steps.access) {
                    row(.askFirst, detail: String(localized: "It shows you a card before it runs one of your Shortcuts or deletes an item from your Apple Reminders lists. You can change this later in its Settings › Access.")) { EmptyView() }
                }
                if AccessRow.remarkable.isAvailable(in: steps.access), let tablet = steps.access?.remarkable {
                    row(.remarkable, detail: String(localized: "It sends documents to your reMarkable instead of printing them, reads back what you write on them, and can move, rename and delete what is there (deleted documents go to its trash).")) {
                        if !tablet.paired {
                            RemarkableCodeFields(connectUrl: tablet.connectUrl, code: $steps.remarkableCode)
                        }
                    }
                }
                row(.reminders, detail: "\(name) may set reminders in SHAFT's own Reminders (not Apple's Reminders app), "
                    + "including ones that fire when you arrive somewhere.") { EmptyView() }
                if AccessRow.appleReminders.isAvailable(in: steps.access),
                   let reminders = steps.access?.appleReminders,
                   let client = session.store?.client,
                   let instance = setup.state.createdInstance {
                    row(.appleReminders, detail: String(localized: "\(name) reads and changes the lists you allow in Apple's Reminders app, for example your shopping list. Changes reach your iPhone and other devices through iCloud, and everyone a list is shared with sees them.")) {
                        appleRemindersRows(reminders, client: client, instance: instance)
                    }
                }
                row(.location, detail: "Where you are, as your iPhone and this Mac share it. The iPhone sends your location with messages by default (Settings › Location). Turn on Share my location and allow Always for background sharing, so \(name) can tell when you arrive somewhere.") { EmptyView() }
            }
            if let tabs = steps.access?.browserTabs, let store = session.store,
               let instance = setup.state.createdInstance {
                group("Your browser") {
                    BrowserTabAccessRows(tabs: tabs, client: store.client, setGrant: { grant, onSuccess in
                        steps.setBrowserGrant(grant, name: instance, store: store, onSuccess: onSuccess)
                    }, updateLinked: { steps.updateLinkedBrowsers($0, name: instance) })
                    .disabled(steps.busy)
                    if let failure = steps.savingBrowserGrant.failure {
                        Text(failure).foregroundStyle(Color.warning)
                    }
                }
            }
            if let store = session.store, let instance = setup.state.createdInstance,
               steps.access?.archive != nil || steps.savingArchiveGrant.failure != nil {
                group(String(localized: "Document archive", table: "DocumentArchive")) {
                    if let archive = steps.access?.archive {
                        ArchiveAccessRows(archive: archive, instance: instance) { grant in
                            steps.setArchiveGrant(grant, name: instance, store: store)
                        }
                        .disabled(steps.busy)
                    }
                    if let failure = steps.savingArchiveGrant.failure {
                        if steps.access?.archive == nil {
                            SetupFailure(message: failure, retry: prepare)
                        } else {
                            Text(failure).foregroundStyle(Color.warning)
                        }
                    }
                }
            }
            google
            group("Elsewhere") {
                row(.web, detail: "Search the web through ScrapeBadger. The key is SHAFT's, for every instance: "
                    + "\(name) never sees it.") { webSearch }
                row(.telegram, detail: "Talk with \(name) from Telegram, through a bot of its own: you create the bot, "
                    + "SHAFT turns it on and pairs your account.") { telegram }
                if let client = session.store?.client, let instance = setup.state.createdInstance {
                    VStack(alignment: .leading, spacing: Design.Space.s4) {
                        HStack(spacing: Design.Space.s8) {
                            Text("Keys for other services").foregroundStyle(Color.textPrimary)
                            Button("Add Key…") {
                                let store = keysStore?.instance == instance
                                    ? keysStore!
                                    : InstanceKeysStore(client: client, instance: instance)
                                keysStore = store
                                addingKey = true
                            }
                            .disabled(steps.granting.running)
                        }
                        Text("You can add more later in its Settings › Keys. For a service with a user name and password, "
                             + "or devices in their maker's cloud, ask \(name) in chat to set it up: it then waits there "
                             + "for you to approve.")
                            .font(.callout).foregroundStyle(Color.textSecondary)
                            .fixedSize(horizontal: false, vertical: true)
                        if let added = keysStore?.keys, !added.isEmpty {
                            Text("Added: \(added.map(\.name).joined(separator: ", "))")
                                .font(.caption).foregroundStyle(Color.brand)
                        }
                    }
                }
                if let ssh = currentSSHStore, let hosts = ssh.hosts {
                    VStack(alignment: .leading, spacing: Design.Space.s4) {
                        HStack(spacing: Design.Space.s8) {
                            Text("SSH hosts").foregroundStyle(Color.textPrimary)
                            Button("Add Host…") { sshSheet = InstanceSSHSheetTarget(store: ssh, destination: .add) }
                                .disabled(steps.granting.running)
                        }
                        Text("You can add more later in its Settings › Access.")
                            .font(.callout).foregroundStyle(Color.textSecondary)
                        if !hosts.isEmpty {
                            Text("Added: \(hosts.map(\.label).joined(separator: ", "))")
                                .font(.caption).foregroundStyle(Color.brand)
                        }
                    }
                } else if let ssh = currentSSHStore, let error = ssh.loadError {
                    Text(verbatim: error).foregroundStyle(Color.warning)
                    Button("Try again") { Task { await ssh.load() } }
                }
            }
        }
        .onAppear(perform: prepare)
        .task(id: sshInstance) {
            guard let instance = sshInstance, let client = session.store?.client else { return }
            if let currentSSHStore {
                await currentSSHStore.load()
            } else {
                sshSheet = nil
                let ssh = InstanceSSHStore(client: client, instance: instance)
                sshStore = ssh
                await ssh.load()
            }
        }
        .sheet(item: $sshSheet) { target in
            if target.store === currentSSHStore { target.sheet() }
        }
        .sheet(isPresented: $settingUpGoogle) {
            GoogleSetupSheet(setup: setup, session: session, steps: steps) { settingUpGoogle = false }
        }
        .sheet(isPresented: $addingKey) {
            if let keysStore {
                InstanceKeySheet(store: keysStore)
            }
        }
    }

    private var sshInstance: String? {
        session.store == nil ? nil : setup.state.createdInstance
    }

    private var currentSSHStore: InstanceSSHStore? {
        guard let sshStore, let instance = sshInstance, let client = session.store?.client,
              sshStore.matches(client: client, instance: instance) else { return nil }
        return sshStore
    }

    /// A checkbox per printer of this Mac, its default one ticked until the operator changes them.
    @ViewBuilder private var printerRows: some View {
        if let printers = steps.access?.printers {
            VStack(alignment: .leading, spacing: Design.Space.s4) {
                ForEach(printers.filter(\.present)) { printer in
                    Toggle(printer.default ? "\(printer.title) (default)" : printer.title, isOn: Binding(
                        get: { printer.granted || steps.chosenPrinters.contains(printer.name) },
                        set: { on in
                            var chosen = steps.chosenPrinters
                            if on { chosen.insert(printer.name) } else { chosen.remove(printer.name) }
                            steps.printerChoices = chosen
                        }
                    ))
                    .toggleStyle(.checkbox)
                    .disabled(printer.granted || steps.granting.running)
                }
                if printers.isEmpty, steps.access?.printersProblem == nil {
                    AccessNote("No printers on this Mac: add one in System Settings › Printers & Scanners.")
                }
                if let problem = steps.access?.printersProblem { AccessNote("Printers: \(problem)") }
            }
        }
    }

    private func prepare() { steps.prepareAccess(store: session.store, setup: setup) }
    private func apply() { steps.applyAccess(store: session.store, setup: setup) }

    private func group<Content: View>(_ title: String, @ViewBuilder _ content: () -> Content) -> some View {
        VStack(alignment: .leading, spacing: Design.Space.s12) {
            Text(title).font(.headline).foregroundStyle(Color.textPrimary)
            content()
        }
        .padding(Design.Space.s12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .elevatedBlock()
    }

    /// One row: its tick (or "On" once granted), the "suggested" tag, a line about it, its own field, and while it is
    /// applied its progress, or the failure that stopped Continue there.
    private func row<Extra: View>(_ row: AccessRow, detail: String, @ViewBuilder extra: () -> Extra) -> some View {
        let on = steps.isOn(row)
        let ticked = steps.accessChecked.contains(row)
        return VStack(alignment: .leading, spacing: Design.Space.s4) {
            HStack(spacing: Design.Space.s8) {
                if on {
                    Label(row.title, systemImage: "checkmark.circle.fill")
                        .foregroundStyle(Color.textPrimary)
                    Text("On").font(.caption).foregroundStyle(Color.brand)
                } else {
                    Toggle(row.title, isOn: checked(row))
                        .toggleStyle(.checkbox)
                        .foregroundStyle(Color.textPrimary)
                        .disabled(steps.granting.running)
                }
                if steps.accessSuggested.contains(row) {
                    Text("suggested")
                        .font(.caption)
                        .foregroundStyle(Color.brand)
                        .padding(.horizontal, Design.Space.s8)
                        .overlay(Capsule().strokeBorder(Color.brand, lineWidth: 1))
                }
            }
            Text(detail).font(.callout).foregroundStyle(Color.textSecondary)
                .fixedSize(horizontal: false, vertical: true)
            if ticked, !on {
                extra()
                    .disabled(steps.granting.running)
                    .textFieldStyle(.roundedBorder)
                    .frame(maxWidth: 480, alignment: .leading)
            }
            if steps.grantingRow == row {
                applying(row)
            }
            if steps.failedRow == row, let failure = steps.granting.failure {
                SetupFailure(message: failure, retry: apply)
            }
        }
        .accessibilityElement(children: .contain)
    }

    private func checked(_ row: AccessRow) -> Binding<Bool> {
        Binding(get: { steps.accessChecked.contains(row) },
                set: { tick in
                    if tick { steps.accessChecked.insert(row) } else { steps.accessChecked.remove(row) }
                })
    }

    @ViewBuilder
    private func applying(_ row: AccessRow) -> some View {
        if row == .telegram, let code = steps.telegramCode {
            TelegramPairingView(code: code, status: steps.telegram, cancel: steps.cancelAccess)
        } else {
            working(row)
        }
    }

    @ViewBuilder
    private func working(_ row: AccessRow) -> some View {
        HStack(spacing: Design.Space.s8) {
            ProgressView().controlSize(.small)
            Text(row == .browser ? "Installing the browser and turning it on: this can take a few minutes…"
                 : row == .telegram ? (steps.telegramStarting ? "Starting the Telegram service…" : "Saving the bot…")
                 : row == .remarkable && steps.access?.remarkable?.paired == false
                    && !steps.remarkableCode.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                    ? String(localized: "Pairing reMarkable…") : "Granting…")
                .foregroundStyle(Color.textSecondary)
            if row == .browser || row == .telegram {
                Button("Cancel") { steps.cancelAccess() }
            }
        }
        if row == .browser {
            Text("Cancel stops the wait here; an install the server has started finishes there.")
                .font(.caption).foregroundStyle(Color.textSecondary)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    // MARK: Rows' own fields

    private func appleRemindersRows(_ reminders: AppleRemindersAccess, client: APIClient,
                                    instance: String) -> some View {
        let presentLists = reminders.lists.filter(\.present)
        let multipleAccounts = Set(presentLists.map(\.account).filter { !$0.isEmpty }).count > 1
        return VStack(alignment: .leading, spacing: Design.Space.s8) {
            if reminders.state != "ready" {
                AppleRemindersPermission(reminders: reminders, client: client) {
                    try await steps.refreshAppleReminders(client: client, name: instance)
                }
            } else {
                Picker("Lists", selection: $steps.appleRemindersAll) {
                    Text("All lists").tag(true)
                    Text("Chosen lists").tag(false)
                }
                .pickerStyle(.radioGroup)
                .labelsHidden()
                if !steps.appleRemindersAll {
                    if presentLists.isEmpty {
                        AccessNote("No lists in Reminders.")
                    } else {
                        VStack(alignment: .leading, spacing: Design.Space.s4) {
                            ForEach(presentLists) { list in
                                Toggle(isOn: Binding(
                                    get: { list.granted || steps.appleRemindersChoices.contains(list.id) },
                                    set: { on in
                                        if on { steps.appleRemindersChoices.insert(list.id) }
                                        else { steps.appleRemindersChoices.remove(list.id) }
                                    }
                                )) {
                                    VStack(alignment: .leading, spacing: 2) {
                                        Text(list.name)
                                        if let detail = AppleRemindersListFormat.detail(list,
                                                                                        multipleAccounts: multipleAccounts) {
                                            Text(detail).font(.caption).foregroundStyle(Color.textSecondary)
                                        }
                                    }
                                }
                                .toggleStyle(.checkbox)
                                .disabled(list.granted)
                            }
                        }
                        .padding(.leading, Design.Space.s24)
                    }
                }
            }
            if let appleRemindersError {
                Text(appleRemindersError).foregroundStyle(Color.warning)
            }
        }
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
            if reminders.state != "ready" { appleRemindersCheck += 1 }
        }
        .task(id: appleRemindersCheck) {
            guard appleRemindersCheck > 0 else { return }
            appleRemindersError = nil
            do {
                _ = try await steps.refreshAppleReminders(client: client, name: instance)
            } catch {
                if !Task.isCancelled {
                    appleRemindersError = APIError.from(error)?.message ?? error.localizedDescription
                }
            }
        }
    }

    private func messengerRows(_ apps: [AccessResponse.Messenger], client: APIClient, instance: String) -> some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            ForEach(apps) { app in
                VStack(alignment: .leading, spacing: Design.Space.s4) {
                    Text(app.name).font(.headline).foregroundStyle(Color.textPrimary)
                    if app.state == "ready" {
                        AccessNote("Ready")
                    } else if app.state == "absent" {
                        AccessNote("This app is not set up on this Mac.")
                    } else {
                        MessengerPermission(messenger: app, client: client) {
                            let fresh = try await steps.refreshMessengers(client: client, name: instance)
                            return fresh.contains { $0.id == app.id && $0.state == "ready" }
                        }
                    }
                    if app.state == "ready" || steps.messengerChoices.contains(app.id) {
                        Toggle("Every conversation", isOn: Binding(
                            get: { app.all || steps.messengerChoices.contains(app.id) },
                            set: { on in
                                if on { steps.messengerChoices.insert(app.id) }
                                else { steps.messengerChoices.remove(app.id) }
                            }
                        ))
                        .toggleStyle(.checkbox)
                        .disabled(app.all)
                    }
                }
            }
            if steps.messengerChoices.isEmpty, steps.failedRow != .messengers,
               !apps.contains(where: { $0.all && $0.state == "ready" }) {
                if apps.contains(where: { $0.state == "ready" }) {
                    AccessNote("Choose Every conversation for an app, or untick Signal and WhatsApp.")
                } else {
                    AccessNote("Make an app ready on this Mac or untick Signal and WhatsApp.")
                }
            }
            if let messengerError {
                Text(messengerError).foregroundStyle(Color.warning)
            }
            AccessNote("Every conversation includes future ones. Choose single conversations later in the instance's Settings › Access.")
        }
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
            messengerCheck += 1
        }
        .task(id: messengerCheck) {
            messengerError = nil
            do {
                _ = try await steps.refreshMessengers(client: client, name: instance)
            } catch {
                if !Task.isCancelled { messengerError = APIError.from(error)?.message ?? error.localizedDescription }
            }
        }
    }

    private var folder: some View {
        let path = steps.accessFolder
        let folderName = URL(fileURLWithPath: pendingWritableFolder ?? path).lastPathComponent
        return HStack(spacing: Design.Space.s12) {
            Button(steps.accessFolder.isEmpty ? "Choose a folder…" : "Choose another…", action: chooseFolder)
            if !steps.accessFolder.isEmpty {
                Text(steps.accessFolder)
                    .font(Design.Text.code)
                    .foregroundStyle(Color.textSecondary)
                    .lineLimit(1)
                    .truncationMode(.middle)
                    .textSelection(.enabled)
                if steps.access?.foldersWritable == true {
                    Picker("Folder access", selection: Binding(
                        get: { steps.accessFolderWritable },
                        set: { writable in
                            if writable {
                                if !steps.accessFolderWritable { pendingWritableFolder = path }
                            } else {
                                steps.accessFolderWritable = false
                            }
                        }
                    )) {
                        Text("Read only").tag(false)
                        Text("Read and write").tag(true)
                    }
                    .labelsHidden()
                    .accessibilityLabel("Folder access")
                    .pickerStyle(.menu)
                    .controlSize(.small)
                    .fixedSize()
                }
            }
        }
        .confirmationDialog("Let \(name) change files in \"\(folderName)\"?", isPresented: Binding(
            get: { pendingWritableFolder != nil },
            set: { if !$0 { pendingWritableFolder = nil } }
        ), titleVisibility: .visible, presenting: pendingWritableFolder) { pending in
            Button("Allow changes") {
                if steps.accessFolder == pending { steps.accessFolderWritable = true }
            }
            Button("Cancel", role: .cancel) {}
        } message: { pending in
            Text("It can change, add and delete files in \(pending), from its next run. SHAFT keeps no old version of them.")
        }
    }

    private func chooseFolder() {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.allowsMultipleSelection = false
        panel.canCreateDirectories = false
        panel.prompt = "Share"
        panel.message = "The folder \(setup.state.createdInstance ?? "your instance") may read"
        if panel.runModal() == .OK, let url = panel.url {
            pendingWritableFolder = nil
            steps.choose(folder: url)
        }
    }

    @ViewBuilder
    private var browser: some View {
        if let installed = steps.access?.browser.installed {
            Text("Chromium \(installed) is installed; Continue turns on the run tool of "
                 + "\(setup.state.createdInstance ?? "your instance").")
                .font(.caption).foregroundStyle(Color.textSecondary)
        }
    }

    private var webSearch: some View {
        VStack(alignment: .leading, spacing: Design.Space.s4) {
            SecureField("ScrapeBadger key", text: $steps.webKey)
            Link("Get a key at scrapebadger.com", destination: Self.scrapeBadger).foregroundStyle(Color.brand)
        }
    }

    private var telegram: some View { TelegramBotFields(setup: steps.telegramSetup) }

    /// The Google rows: what may be read there, each through the guided setup (a project and an OAuth client of the
    /// operator's own in Google Cloud, a sign-in, then the pickers).
    private var google: some View {
        let progress = setup.state.google
        let problem = GoogleScopes.problem(chosen: steps.googleChosen, signedIn: progress.isDone(.signIn))
        return group("Google — one-time setup, about 10 minutes, guided") {
            row(.mail, detail: "Gmail, the labels you pick: \(name) reads what you file there, never sends. "
                + "Settings can grant the whole mailbox later.") {
                EmptyView()
            }
            row(.calendar, detail: "The calendars you pick, each read-only or also able to change events.") {
                EmptyView()
            }
            row(.drive, detail: "Drive, read-only: its own files, or also those shared with you.") { EmptyView() }
            row(.chat, detail: "Google Chat, read-only (Google Workspace accounts).") { EmptyView() }
            HStack(spacing: Design.Space.s12) {
                Button(progress.resume == nil ? "Google is set up — grant more…"
                       : progress.done.isEmpty ? "Set up Google…" : "Continue the Google setup…") {
                    settingUpGoogle = true
                }
                .disabled(steps.googleChosen.isEmpty || problem != nil || steps.granting.running
                          || steps.savingBrowserGrant.running || steps.savingArchiveGrant.running)
                if steps.googleChosen.isEmpty {
                    Text("Tick what \(name) may read in Google first.")
                        .font(.caption).foregroundStyle(Color.textSecondary)
                }
            }
            if let problem {
                Text(problem)
                    .font(.callout).foregroundStyle(Color.warning)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    private var name: String { setup.state.createdInstance ?? "your instance" }
}
