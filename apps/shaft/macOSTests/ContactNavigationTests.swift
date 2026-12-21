import Testing

/// The contact conversation pushed over Contacts (`SidebarPlace.keeping`). On the Mac, a thread or another sidebar row
/// chosen over an open contact changed nothing on screen: the contact stayed on top (2026-12-16).
struct ContactNavigationTests {
    @Test func anotherSidebarRowClosesTheContact() {
        for place in [SidebarPlace.chat, .meetings, .reminders, .approvals, .waiting, .unread, .calendar, .artifacts, .commitments] {
            #expect(place.keeping(contact: "paolo", chosen: false) == nil, "\(place)")
            #expect(place.keeping(contact: "paolo", chosen: true) == nil, "\(place)")
        }
    }

    @Test func contactsChosenAgainShowsTheList() {
        #expect(SidebarPlace.contacts.keeping(contact: "paolo", chosen: true) == nil)
    }

    @Test func contactsStillShownKeepsTheContact() {
        #expect(SidebarPlace.contacts.keeping(contact: "paolo", chosen: false) == "paolo")
    }
}
