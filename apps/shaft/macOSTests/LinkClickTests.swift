import AppKit
import Testing

struct LinkClickTests {
    @Test func aPlainClickOpensATab() {
        #expect(LinkClick.of([]) == .tab)
        #expect(LinkClick.of(.shift) == .tab)
        #expect(LinkClick.of(.control) == .tab)
    }

    @Test func commandOpensATabBehind() {
        #expect(LinkClick.of(.command) == .background)
        #expect(LinkClick.of([.command, .shift]) == .background)
    }

    @Test func optionOpensAWindow() {
        #expect(LinkClick.of(.option) == .window)
        #expect(LinkClick.of([.option, .command]) == .window)
    }
}
