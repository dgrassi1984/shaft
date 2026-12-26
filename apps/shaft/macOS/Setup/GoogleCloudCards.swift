import AppKit
import SHAFTKit
import SwiftUI
import UniformTypeIdentifiers

struct GoogleCloudCard<Actions: View>: View {
    let stage: GoogleSetupStage
    let chosen: Set<AccessRow>
    let name: String
    var showNeeded = true
    @ViewBuilder let actions: () -> Actions

    var body: some View {
        switch stage {
        case .project: projectCard
        case .apis: apisCard
        case .audience: audienceCard
        case .scopes: scopesCard
        case .client: clientCard
        case .json, .signIn, .grants: EmptyView()
        }
    }

    private func sentence(_ text: String) -> some View {
        Text(text).foregroundStyle(Color.textPrimary).fixedSize(horizontal: false, vertical: true)
    }

    private func link(_ title: String, _ url: String) -> some View {
        Link(destination: URL(string: url)!) {
            Label(title, systemImage: "arrow.up.right.square")
        }
        .foregroundStyle(Color.brand)
    }

    private var projectCard: some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            sentence("Sign in to Google Cloud with your Google account, create a project (any name, e.g. SHAFT) and "
                     + "make sure it is the project selected at the top of the console for the next cards.")
            link("Create a project", "https://console.cloud.google.com/projectcreate")
            actions()
        }
    }

    private var apisCard: some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            sentence("Open each API below in your project and click Enable.")
            ForEach(GoogleScopes.apis(for: chosen), id: \.id) { api in
                link(api.title, api.library.absoluteString)
            }
            if chosen.contains(.chat) {
                sentence("Google Chat also needs its Chat app described: on the Chat API's Configuration tab, enter an "
                         + "app name, an avatar URL and a description, turn off Enable interactive features (SHAFT "
                         + "only reads, so it needs no HTTP endpoint URL or other connection settings), and save. "
                         + "Chat works only with a Google Workspace account.")
                link("Chat API configuration", "https://console.cloud.google.com/apis/api/chat.googleapis.com/hangouts-chat")
            }
            sentence("To let the instance propose changes to Google Docs, also enable these APIs.")
            ForEach(GoogleScopes.documentAPIs(for: chosen), id: \.id) { api in
                link(api.title, api.library.absoluteString)
            }
            actions()
        }
    }

    private var audienceCard: some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            sentence("Open Google Auth Platform. If it says it is not configured yet, click Get started: app name "
                     + "SHAFT, your address as support and contact email, and Audience External. Choose Internal "
                     + "instead only if your account belongs to a Google Workspace organisation and only its people "
                     + "will sign in.")
            link("Google Auth Platform", "https://console.cloud.google.com/auth/overview")
            sentence("Then, for External: on Audience, click Publish app so the publishing status reads In "
                     + "production. While it says Testing, Google lets only listed test users sign in, and their "
                     + "sign-in stops working after 7 days, so \(name) would lose Google a week after each sign-in.")
            link("Audience", "https://console.cloud.google.com/auth/audience")
            sentence("Google does not require verification for an app only you use (fewer than 100 users). Until it is "
                     + "verified, Google's sign-in page shows an \"unverified app\" warning: continue past it.")
            Text("Internal apps have no Testing status, so the 7-day limit does not apply to them.")
                .font(.callout).foregroundStyle(Color.textSecondary)
                .fixedSize(horizontal: false, vertical: true)
            link("Google's rule on refresh tokens", "https://developers.google.com/identity/protocols/oauth2#expiration")
            actions()
        }
    }

    private var scopesCard: some View {
        let card = GoogleScopes.card(for: chosen)
        let text = card.map(\.scope.url).joined(separator: "\n")
        return VStack(alignment: .leading, spacing: Design.Space.s8) {
            sentence("In Google Auth Platform → Data Access, click Add or remove scopes, paste all of these under "
                     + "Manually add scopes, click Add to table, then Update and Save. SHAFT's sign-in asks for every one "
                     + (showNeeded ? "of them; those marked are what your choices need now, the others serve later grants."
                        : "of them so you can choose what to grant in Access."))
            VStack(alignment: .leading, spacing: 2) {
                ForEach(card, id: \.scope.url) { item in
                    VStack(alignment: .leading, spacing: 2) {
                        HStack(spacing: Design.Space.s8) {
                            Text(item.scope.url)
                                .font(Design.Text.code)
                                .foregroundStyle(Color.textPrimary)
                                .textSelection(.enabled)
                            if showNeeded && item.chosen {
                                Text("needed for your choices").font(.caption).foregroundStyle(Color.brand)
                            }
                        }
                        if let purpose = item.scope.purpose {
                            Text(purpose).font(.caption).foregroundStyle(Color.textSecondary)
                        }
                    }
                }
            }
            HStack(spacing: Design.Space.s12) {
                Button("Copy all the scopes") {
                    NSPasteboard.general.clearContents()
                    NSPasteboard.general.setString(text, forType: .string)
                }
                link("Data Access", "https://console.cloud.google.com/auth/scopes")
            }
            actions()
        }
    }

    private var clientCard: some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            sentence("In Google Auth Platform → Clients, click Create client, choose Application type Desktop app, "
                     + "name it SHAFT and click Create. In the OAuth client created window that opens, click "
                     + "Download JSON before you close it: the next card takes that file, and Google shows the secret "
                     + "only in that window. If you already closed it, delete the client in Clients and create it "
                     + "again.")
            link("Clients", "https://console.cloud.google.com/auth/clients")
            actions()
        }
    }
}

struct GoogleClientJSONDrop: View {
    let disabled: Bool
    let choose: @MainActor () -> Void
    let save: @MainActor @Sendable (URL) -> Void
    @State private var dropping = false

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            Text("Drop the file Download JSON saved (client_secret_….json) here, or choose it. SHAFT keeps its "
                     + "client ID and secret in the server's .env on this Mac; the app keeps nothing of it.")
                .foregroundStyle(Color.textPrimary).fixedSize(horizontal: false, vertical: true)
            VStack(spacing: Design.Space.s8) {
                Image(systemName: "doc.badge.arrow.up").font(.title).foregroundStyle(Color.brand)
                Text(dropping ? "Drop it" : "Drop the client's JSON here").foregroundStyle(Color.textSecondary)
                Button("Choose the JSON…", action: choose)
            }
            .frame(maxWidth: .infinity)
            .padding(Design.Space.s16)
            .background(RoundedRectangle(cornerRadius: Design.Radius.card, style: .continuous)
                .strokeBorder(dropping ? Color.brand : Color.hairline, style: StrokeStyle(lineWidth: 1.5, dash: [6])))
            .onDrop(of: [.fileURL], isTargeted: $dropping) { providers in
                guard let provider = providers.first else { return false }
                _ = provider.loadObject(ofClass: URL.self) { [save] url, _ in
                    guard let url else { return }
                    Task { @MainActor in save(url) }
                }
                return true
            }
            .disabled(disabled)
        }
    }

    static func choose(_ save: @MainActor (URL) -> Void) {
        let panel = NSOpenPanel()
        panel.allowedContentTypes = [.json]
        panel.allowsMultipleSelection = false
        panel.canChooseDirectories = false
        panel.prompt = "Use"
        panel.message = "The Desktop app client's JSON from Google Cloud"
        if panel.runModal() == .OK, let url = panel.url { save(url) }
    }
}
