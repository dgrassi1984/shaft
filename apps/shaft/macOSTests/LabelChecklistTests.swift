import Testing

/// The folded label list in instance settings: what its row says and what the filter keeps.
struct LabelChecklistTests {
    @Test func summaryNamesChosenLabels() {
        #expect(LabelChecklist.summary(chosen: []) == "None chosen")
        #expect(LabelChecklist.summary(chosen: ["Work"]) == "Work")
        #expect(LabelChecklist.summary(chosen: ["Work", "Family"]) == "Work, Family")
        #expect(LabelChecklist.summary(chosen: ["Work", "Family", "A", "B", "C"]) == "Work, Family and 3 more")
    }

    @Test func filterIgnoresCaseAndAccents() {
        let labels = ["Università", "Work/Clients", "Family", "INBOX"]
        #expect(LabelChecklist.matching(labels, filter: "") == labels)
        #expect(LabelChecklist.matching(labels, filter: "  ") == labels)
        #expect(LabelChecklist.matching(labels, filter: "universita") == ["Università"])
        #expect(LabelChecklist.matching(labels, filter: "inb") == ["INBOX"])
        #expect(LabelChecklist.matching(labels, filter: "clients") == ["Work/Clients"])
        #expect(LabelChecklist.matching(labels, filter: "zzz").isEmpty)
    }
}
