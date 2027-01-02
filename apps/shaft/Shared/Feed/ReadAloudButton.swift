import Observation
import SHAFTKit
import SwiftUI

/// Serializes voice lookups as well as playback across chat screens.
@MainActor
@Observable
final class ReadAloudRequests {
    static let shared = ReadAloudRequests()
    @ObservationIgnored private var lookup: Task<Void, Never>?
    @ObservationIgnored private var timeout: Task<Void, Never>?
    @ObservationIgnored private var generation = 0
    @ObservationIgnored private var owner: ObjectIdentifier?
    private(set) var requested: String?
    private var voiceOwners: Set<ObjectIdentifier> = []
    #if os(iOS)
    var carHandoff: CarHandoff?

    func carHandoffOffer(for screen: ChatScreenModel, now: Date) -> CarHandoff.Offer? {
        let chat = screen.chat
        guard let handoff = carHandoff, chat.confirmed, let content = chat.feed?.content, !content.archived,
              content.queued.isEmpty,
              !chat.unsent.contains(where: { $0.created > handoff.time }) else { return nil }
        let playingKey = handoff.playedKey.flatMap { key in
            ReadAloudPlayer.shared.playing == screen.readAloudID(key) ? key : nil
        }
        return handoff.offer(instance: chat.instance, ref: chat.ref, chatID: chat.chatID,
                             items: content.items, now: now, talkOpen: screen.showVoice || !voiceOwners.isEmpty,
                             playingKey: playingKey)
    }
    #endif

    func isActive(_ id: String) -> Bool {
        ReadAloudPlayer.shared.playing == id || requested == id
    }

    func beginVoice(_ owner: VoiceScreenModel) {
        voiceOwners.insert(ObjectIdentifier(owner))
        #if os(iOS)
        carHandoff?.dismiss()
        #endif
        stop()
    }

    func endVoice(_ owner: VoiceScreenModel) {
        voiceOwners.remove(ObjectIdentifier(owner))
    }

    /// Talk is open in some chat.
    var voiceOpen: Bool { !voiceOwners.isEmpty }

    /// The last voice assignment for this instance and language.
    private func identifier(_ client: APIClient, _ instance: String, _ language: VoiceLanguage) -> String? {
        client.cachedVoice(instance, language: language)?.identifier
    }

    /// Read the message in voice mode's voice for this instance: voice mode's language on this device and the voice
    /// chosen for it, whatever language the message is in. Like voice mode, it asks the server for the current choice;
    /// a server slower than 2 s gets the last assignment saved on this device.
    func toggle(id: String, source: String, screen: ChatScreenModel, client: APIClient) {
        #if os(iOS)
        guard IOSAudioUse.shared.owner != .meeting else { return }
        #endif
        let stopping = isActive(id)
        stop()
        guard !stopping, !screen.showVoice, voiceOwners.isEmpty else { return }
        let instance = screen.instance
        let language = VoicePreferences.language(for: instance)
        owner = ObjectIdentifier(screen)
        requested = id
        let mine = generation
        lookup = Task {
            _ = try? await client.voices(instance)
            finish(mine, id: id, source: source, identifier: identifier(client, instance, language), language: language,
                   screen: screen, client: client)
        }
        timeout = Task {
            do { try await Task.sleep(for: .seconds(2)) } catch { return }
            finish(mine, id: id, source: source, identifier: identifier(client, instance, language), language: language,
                   screen: screen, client: client)
        }
    }

    private func finish(_ mine: Int, id: String, source: String, identifier: String?,
                        language: VoiceLanguage, screen: ChatScreenModel, client: APIClient) {
        guard generation == mine else { return }
        generation += 1
        lookup?.cancel()
        timeout?.cancel()
        lookup = nil
        timeout = nil
        requested = nil
        guard !screen.showVoice, voiceOwners.isEmpty else { owner = nil; return }
        ReadAloudPlayer.shared.toggle(id: id, markdown: source, voiceIdentifier: identifier, language: language,
                                      speed: client.cachedSpeed(screen.instance), client: client)
        #if os(iOS)
        if ReadAloudPlayer.shared.playing == id, let offer = carHandoffOffer(for: screen, now: .now),
           screen.readAloudID(offer.key) == id {
            carHandoff?.markPlayed(offer)
        }
        #endif
    }

    func stop(owner screen: ChatScreenModel? = nil) {
        if let screen, owner != ObjectIdentifier(screen) { return }
        generation += 1
        lookup?.cancel()
        timeout?.cancel()
        lookup = nil
        timeout = nil
        requested = nil
        owner = nil
        ReadAloudPlayer.shared.stop()
    }
}

struct ReadAloudButton: View {
    let id: String
    let source: String
    var readLabel: LocalizedStringKey = "Read aloud"
    @Environment(ChatScreenModel.self) private var screen
    @Environment(InstancesStore.self) private var store
    private var playing: Bool { ReadAloudRequests.shared.isActive(id) }
    private var label: LocalizedStringKey { playing ? "Stop reading" : readLabel }

    var body: some View {
        Button {
            ReadAloudRequests.shared.toggle(id: id, source: source, screen: screen, client: store.client)
        } label: {
            QuietIcon(symbol: playing ? "stop.fill" : "play")
        }
        .buttonStyle(.plain)
        .accessibilityLabel(Text(label))
        .disabled(screen.showVoice)
        #if os(macOS)
        .help(Text(label))
        #endif
    }
}

extension ChatScreenModel {
    func readAloudID(_ key: String) -> String {
        "\(instance)/\(chat.ref.cid ?? "current")/\(key)"
    }

    func stopReadAloud() { ReadAloudRequests.shared.stop(owner: self) }

    func stopReadAloudForVoice() { ReadAloudRequests.shared.stop() }
}
