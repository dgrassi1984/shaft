import Foundation
import Observation
import SHAFTKit

@MainActor
@Observable
final class ContactsStore {
    let client: APIClient
    private(set) var response: ContactsResponse?
    private(set) var refreshing = false
    private(set) var busy = false
    private(set) var contactsRead = ReadState()
    var loadError: String? { contactsRead.failure }
    var actionError: String?
    @ObservationIgnored private var etag: String?
    @ObservationIgnored private var writeRevision = 0
    @ObservationIgnored private var reads = 0

    init(client: APIClient) {
        self.client = client
    }

    var hasConversations: Bool {
        response?.contacts.contains { $0.level != nil && $0.waiting != nil } == true
    }

    var waiting: Int { response?.contacts.reduce(0) { $0 + ($1.waiting ?? 0) } ?? 0 }

    var pollInterval: Duration {
        if response?.contacts.contains(where: { $0.state.isPairing }) == true { return .seconds(3) }
        if response?.settingUp == true { return .seconds(1) }
        return .seconds(30)
    }

    func refresh(polling: Bool = false) async {
        guard !busy else { return }
        // The newest read wins. One that waited for an earlier read would end with nothing when the pane is built
        // again and the earlier read's task is cancelled.
        reads += 1
        let read = reads
        // Only the first load and explicit refreshes need visible progress.
        if !refreshing, !polling || contactsRead.isPending(hasRows: response != nil) { refreshing = true }
        defer { if read == reads, refreshing { refreshing = false } }
        let revision = writeRevision
        do {
            let result = try await client.contacts(etag: etag)
            guard !Task.isCancelled, revision == writeRevision, read == reads else { return }
            if case let .value(answer, tag) = result {
                if response != answer { response = answer }
                etag = tag
            }
            if !contactsRead.confirmed { contactsRead.succeed() }
        } catch {
            guard !Task.isCancelled, revision == writeRevision, read == reads else { return }
            guard let api = APIError.from(error) else { return }
            let message = api.status == 404
                ? String(localized: "Contacts needs a newer SHAFT server. Update it in Settings → Server.")
                : api.message
            if contactsRead.failure != message { contactsRead.fail(message) }
        }
    }

    func apply(_ action: (APIClient) async throws -> ContactsResponse) async -> ContactsResponse? {
        guard !busy else { return nil }
        writeRevision += 1
        busy = true
        actionError = nil
        defer { busy = false }
        do {
            let answer = try await action(client)
            response = answer
            etag = nil
            contactsRead.succeed()
            return answer
        } catch {
            actionError = APIError.from(error)?.message ?? error.localizedDescription
            return nil
        }
    }

    /// Invites an ended contact again (same name, instance and topics); answers the new contact, which holds the link.
    func reinvite(_ contact: Contact) async -> Contact? {
        guard contact.state.canInviteAgain else { return nil }
        let answer = await apply { try await $0.reinviteContact(contact.id) }
        return answer?.contact
    }

    func reviewedVersion(instance: String, path: String, shown: String) async throws -> DocumentDetail? {
        let latest = try await client.doc(instance, path: path)
        return latest.text.utf8.elementsEqual(shown.utf8) ? latest : nil
    }
}

struct ContactInvitationPresentation {
    struct Item: Identifiable {
        let id = UUID()
        var link: ContactInvitationLink
    }

    private(set) var item: Item?

    mutating func receive(_ pending: ContactInvitationLink, hostAvailable: Bool) -> Bool {
        guard item != nil || hostAvailable else { return false }
        if item == nil {
            item = Item(link: pending)
        } else {
            item?.link = pending
        }
        return true
    }

    mutating func dismiss(_ id: Item.ID, link: ContactInvitationLink? = nil) {
        guard item?.id == id, link == nil || item?.link == link else { return }
        item = nil
    }
}
