import Foundation
import SHAFTKit

/// What the main window's detail pane shows. A sidebar row is a destination (HIG, Sidebars and Split views): choosing a
/// chat, Meetings or Reminders shows it in the same pane, where a sheet or a window of its own used to cover the chat.
enum SidebarPlace: Hashable {
    case chat
    case meetings
    case reminders
    case approvals
    case contacts
    case waiting
    case unread
    case calendar
    case artifacts
    case commitments
    /// An artifact or a document over the whole pane, with what its pop out offers (a pinned row, a link in one).
    case page(SidebarPin)
}

extension SidebarPlace {
    /// The contact conversation still pushed once the detail pane shows `self`: none anywhere but Contacts, and none
    /// when Contacts is chosen again (its list). The window's navigation stack holds that push, not the Contacts
    /// screen: a destination registered by a screen that went stayed on top, on iPad and then on the Mac, where a
    /// thread or another sidebar row chosen over a contact changed nothing on screen (2026-12-16).
    func keeping(contact open: String?, chosen: Bool) -> String? {
        self == .contacts && !chosen ? open : nil
    }

    /// Whether the pane shows `pin`: its sidebar row is drawn selected. By the pin's id, as its title and version
    /// change while it shows.
    func shows(_ pin: SidebarPin) -> Bool {
        if case .page(let shown) = self { return shown.id == pin.id }
        return false
    }

    /// The artifact or document shown over the pane, if any.
    var page: SidebarPin? {
        if case .page(let pin) = self { return pin }
        return nil
    }
}

extension SidebarPin {
    /// What a link in a shown page opens: an artifact by its comment target (`notes/artifacts/<slug>/`), else a document.
    static func linked(_ path: String, instance: String) -> SidebarPin {
        if let slug = ArtifactTarget.slug(of: path) {
            return SidebarPin(instance: instance, slug: slug, title: slug, version: "")
        }
        return SidebarPin(instance: instance, document: path)
    }
}
