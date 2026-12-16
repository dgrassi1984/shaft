import Foundation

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
}

extension SidebarPlace {
    /// The contact conversation still pushed once the detail pane shows `self`: none anywhere but Contacts, and none
    /// when Contacts is chosen again (its list). The window's navigation stack holds that push, not the Contacts
    /// screen: a destination registered by a screen that went stayed on top, on iPad and then on the Mac, where a
    /// thread or another sidebar row chosen over a contact changed nothing on screen (2026-12-16).
    func keeping(contact open: String?, chosen: Bool) -> String? {
        self == .contacts && !chosen ? open : nil
    }
}
