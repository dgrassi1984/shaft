import SHAFTKit
import SwiftUI
#if os(macOS)
import AppKit
#endif

struct BrowserTabAccessRows: View {
    let tabs: AccessResponse.BrowserTabs
    let client: APIClient
    var showEmpty = true
    let setGrant: (AccessGrant, (() -> Void)?) -> Void
    let updateLinked: ([AccessResponse.BrowserTabs.LinkedBrowser]) -> Void
    @State private var confirming = false
    @State private var confirmingAct = false
    @State private var site = ""
    #if os(macOS)
    @State private var connecting = false
    #endif

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s4) {
            Toggle(isOn: Binding(get: { tabs.on }, set: { on in
                if on { confirming = true }
                else { setGrant(.browserTabs(on: false), nil) }
            })) {
                Label("Read my open tabs", systemImage: "macwindow")
            }
            .toggleStyle(.switch)
            AccessNote("When you write to it, it can list and read the tabs open in your browser, and open public web pages in background tabs without bringing the browser forward. Without Act in my browser, it never clicks or types.")
        }
        .alert("Allow access to your open tabs?", isPresented: $confirming) {
            Button("Cancel", role: .cancel) {}
            Button("Allow") { setGrant(.browserTabs(on: true), nil) }
        } message: {
            Text("It can read every open tab, including bank, mail and messages pages, and open public pages signed in as you. "
                 + "This goes beyond the labels and conversations you chose elsewhere. "
                 + "The text it reads goes to the model's provider.")
        }
        if tabs.on {
            Toggle("Also when it works on its own", isOn: Binding(get: { tabs.alone }, set: {
                setGrant(.browserTabsAlone(on: $0), nil)
            }))
            .toggleStyle(.switch)
            VStack(alignment: .leading, spacing: Design.Space.s4) {
                Toggle(isOn: Binding(get: { tabs.act }, set: { on in
                    if on { confirmingAct = true }
                    else { setGrant(.browserAct(on: false), nil) }
                })) {
                    Label("Act in my browser", systemImage: "cursorarrow.click")
                }
                .toggleStyle(.switch)
                AccessNote("Only when you write to it. It clicks and types in tabs it opens, signed in as you, and in your own tabs only when you ask. It asks you before sending, publishing, buying, deleting or changing an account, though recognising those is not infallible. It never enters your passwords, codes or cards, and only reads on bank and payment sites. When it signs up for you, SHAFT makes a password and keeps it in Keys, where you can view, change or delete it. Stop on the page, in the SHAFT extension, or this switch ends it at once.")
            }
            .alert("Allow acting in your browser?", isPresented: $confirmingAct) {
                Button("Cancel", role: .cancel) {}
                Button("Allow") { setGrant(.browserAct(on: true), nil) }
            } message: {
                Text("Only when you write to it: it clicks and types in tabs it opens, signed in as you, and in your own tabs only when you ask. "
                     + "It asks you before sending, publishing, buying, deleting or changing an account, though recognising those is not infallible. "
                     + "It never enters your passwords, codes or cards, and only reads on bank and payment sites. "
                     + "When it signs up for you, SHAFT makes a password and keeps it in Keys, where you can view, change or delete it. "
                     + "Stop on the page, in the SHAFT extension, or this switch ends it at once.")
            }
            VStack(alignment: .leading, spacing: Design.Space.s8) {
                Text("Never these sites").font(.headline)
                ForEach(tabs.never, id: \.self) { host in
                    HStack {
                        Text(host)
                        Spacer()
                        Button("Remove", role: .destructive) {
                            setGrant(.browserNever(host, action: "revoke"), nil)
                        }
                        .buttonStyle(.borderless)
                        .accessibilityLabel("Remove \(host)")
                    }
                }
                let host = site.trimmingCharacters(in: .whitespacesAndNewlines)
                HStack {
                    TextField("Site address", text: $site, prompt: Text("example.com"))
                        .autocorrectionDisabled()
                        #if os(iOS)
                        .textInputAutocapitalization(.never)
                        #endif
                    Button("Add") { setGrant(.browserNever(host)) { site = "" } }
                        .buttonStyle(.borderless)
                        .disabled(host.isEmpty)
                }
            }
        }
        BrowserTabsStatus(linked: tabs.linked, act: tabs.on && tabs.act, showEmpty: showEmpty)
        #if os(macOS)
        Button("Connect a browser…") { connecting = true }
            .sheet(isPresented: $connecting) {
                BrowserConnectionSheet(client: client, linked: tabs.linked, act: tabs.on && tabs.act,
                                       updateLinked: updateLinked)
            }
        #else
        AccessNote("Connect your browser from the SHAFT app on the Mac.")
        #endif
    }
}

private struct BrowserTabsStatus: View {
    let linked: [AccessResponse.BrowserTabs.LinkedBrowser]
    let act: Bool
    var showEmpty = true

    var body: some View {
        let allowed = Set(linked.filter(\.allSites).map(\.browser)).sorted()
        VStack(alignment: .leading, spacing: Design.Space.s4) {
            if linked.isEmpty && showEmpty { AccessNote("No browser connected") }
            ForEach(allowed, id: \.self) { browser in
                AccessNote("\(browser) connected")
            }
            if linked.contains(where: { !$0.allSites }) {
                AccessNote("Connected, but not allowed to see all tabs yet")
            }
            ForEach(Set(linked.filter { $0.outdated == true }.map(\.browser)).sorted(), id: \.self) { browser in
                Text("\(browser) is still running an older SHAFT extension, so it can't open pages. Update the SHAFT app on the Mac, then open \(browser)'s extensions page and press Reload on SHAFT Browser Tabs, or restart \(browser).")
                    .foregroundStyle(Color.warning)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if act {
                ForEach(Set(linked.filter { $0.canAct != true }.map(\.browser)).sorted(), id: \.self) { browser in
                    Text("\(browser) is running an older SHAFT extension, so it can't act in your browser. Update the SHAFT app on the Mac and the extension updates itself.")
                        .foregroundStyle(Color.warning)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
        }
    }
}

#if os(macOS)
private struct BrowserConnectionSheet: View {
    let client: APIClient
    let linked: [AccessResponse.BrowserTabs.LinkedBrowser]
    let act: Bool
    let updateLinked: ([AccessResponse.BrowserTabs.LinkedBrowser]) -> Void
    @Environment(\.dismiss) private var dismiss
    @State private var installed: [BrowserLink.Browser] = []
    @State private var scanned = false
    @State private var registered: Set<BrowserLink.Browser> = []
    @State private var refreshed: [AccessResponse.BrowserTabs.LinkedBrowser]?
    @State private var copied: BrowserLink.Browser?
    @State private var actionError: String?
    @State private var connectionsRead = ReadState()
    @State private var readGeneration = 0
    private let link = BrowserLink()

    private static let storeAddress: URL? = nil

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s12) {
            Text("Connect a browser").font(.title2.bold())
            let browsers = refreshed ?? linked
            BrowserTabsStatus(linked: browsers, act: act, showEmpty: connectionsRead.confirmed)
            LoadWarnings(connectionsRead.failure) { await readConnections() }
            if connectionsRead.isPending(hasRows: !browsers.isEmpty) {
                LoadPending("Checking the browser connection…")
            } else if connectionsRead.isUpdating(hasRows: !browsers.isEmpty) {
                LoadUpdating()
            }
            if (refreshed ?? linked).contains(where: { !$0.allSites }) {
                AccessNote("Open the SHAFT extension and choose Allow access to all tabs.")
            }

            if !scanned {
                LoadPending("Checking for installed browsers…")
            } else if installed.isEmpty {
                AccessNote("No supported browser is installed on this Mac.")
            }
            ForEach(installed, id: \.self) { browser in
                let hasManifest = registered.contains(browser)
                HStack {
                    Text(browser.rawValue)
                    Spacer()
                    Button(hasManifest ? "Disconnect" : "Connect") { setRegistered(!hasManifest, browser: browser) }
                        .accessibilityLabel(hasManifest ? "Disconnect \(browser.rawValue)" : "Connect \(browser.rawValue)")
                }
            }
            if !installed.isEmpty {
                AccessNote("Disconnect removes the link for future connections. To end an active connection, turn off the SHAFT extension in your browser.")
                Divider()
                if let storeAddress = Self.storeAddress {
                    Link("Open in the Chrome Web Store", destination: storeAddress)
                } else {
                    manualSteps
                }
            }
            if let actionError {
                Text(actionError).foregroundStyle(Color.warning)
            }
            HStack {
                Spacer()
                Button("Done") { dismiss() }
                    .keyboardShortcut(.defaultAction)
            }
        }
        .padding(Design.Space.s20)
        .uxScreen("settings.browser.connection")
        .frame(width: 480)
        .task {
            installed = BrowserLink.installed()
            registered = Set(installed.filter { FileManager.default.fileExists(atPath: link.manifestURL(for: $0).path) })
            scanned = true
            await refreshStatus()
        }
    }

    private var manualSteps: some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            Text("Load the extension").font(.headline)
            Text("1. Copy your browser's extensions page address, then paste it into its address bar.")
            ForEach(installed, id: \.self) { browser in
                HStack {
                    Text(browser.extensionsAddress).textSelection(.enabled)
                    Spacer()
                    Button(copied == browser ? "Copied" : "Copy") { copyAddress(for: browser) }
                        .accessibilityLabel("Copy \(browser.rawValue) extensions page address")
                }
                .padding(.leading, Design.Space.s16)
            }
            Text("2. Turn on Developer mode.")
            Text("3. Click Load unpacked.")
            Text("4. Choose the browser-extension folder.")
            Button("Show Extension Folder", action: showExtensionFolder)
                .padding(.leading, Design.Space.s16)
        }
    }

    private func setRegistered(_ connect: Bool, browser: BrowserLink.Browser) {
        actionError = nil
        if connect, !link.isInstalledApp {
            // The browser keeps this copy's path: one on a disk image or in a build folder would go away.
            actionError = String(localized: "Move SHAFT to your Applications folder and open it from there, then connect.")
            return
        }
        do {
            if connect {
                try link.install(browser)
                registered.insert(browser)
            } else {
                try link.remove(browser)
                registered.remove(browser)
            }
        } catch {
            actionError = error.localizedDescription
        }
    }

    private func copyAddress(for browser: BrowserLink.Browser) {
        actionError = nil
        NSPasteboard.general.clearContents()
        if NSPasteboard.general.setString(browser.extensionsAddress, forType: .string) {
            copied = browser
        } else {
            copied = nil
            actionError = String(localized: "Couldn't copy the extensions page address.")
        }
    }

    private func showExtensionFolder() {
        actionError = nil
        guard let folder = Bundle.main.url(forResource: "browser-extension", withExtension: nil) else {
            actionError = String(localized: "The browser-extension folder is missing from this copy of SHAFT.")
            return
        }
        NSWorkspace.shared.activateFileViewerSelecting([folder])
    }

    private func readConnections() async {
        readGeneration += 1
        let generation = readGeneration
        do {
            let fresh = try await client.linkedBrowsers()
            guard !Task.isCancelled, generation == readGeneration else { return }
            refreshed = fresh
            updateLinked(fresh)
            connectionsRead.succeed()
        } catch {
            if !Task.isCancelled, generation == readGeneration { connectionsRead.fail(error) }
        }
    }

    private func refreshStatus() async {
        while !Task.isCancelled {
            await readConnections()
            do {
                try await Task.sleep(for: .seconds(2))
            } catch {
                return
            }
        }
    }
}
#endif
