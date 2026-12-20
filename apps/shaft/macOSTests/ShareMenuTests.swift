import Testing

struct ShareMenuTests {
    @Test func enabledExtension() {
        #expect(ShareMenuState.parse("+    com.example.shaft.ShareExtension(1.0)\n") == .on)
    }

    @Test func disabledExtension() {
        #expect(ShareMenuState.parse("     com.example.shaft.ShareExtension(1.0)\n") == .off)
        #expect(ShareMenuState.parse("-    com.example.shaft.ShareExtension(1.0)\n") == .off)
    }

    @Test func anyEnabledCopyCounts() {
        let disabled = "-    com.example.shaft.ShareExtension(1.0)\n     com.example.shaft.ShareExtension(2.0)\n"
        #expect(ShareMenuState.parse(disabled) == .off)
        #expect(ShareMenuState.parse(disabled + "  +    com.example.shaft.ShareExtension(3.0)\n") == .on)
    }

    @Test func noRegisteredExtension() {
        #expect(ShareMenuState.parse("") == .notRegistered)
        #expect(ShareMenuState.parse(" \n\t\n") == .notRegistered)
    }
}
