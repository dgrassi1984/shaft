import SHAFTKit
import SwiftUI

extension GroupContextSheet {
    func actionsMenu<Actions: View>(_ text: String, @ViewBuilder actions: () -> Actions) -> some View {
        Menu(content: actions) {
            Label("Actions for \(text)", systemImage: "ellipsis.circle").labelStyle(.iconOnly)
        }
        .iconMenu()
        .accessibilityLabel("Actions for \(text)")
    }

    func proposalsSection(_ proposals: [GroupContext.Proposal], content: GroupContext) -> some View {
        Section {
            ForEach(proposals) { proposal in
                VStack(alignment: .leading, spacing: Design.Space.s4) {
                    Text(proposalLabel(proposal)).font(.caption).foregroundStyle(Color.textSecondary)
                    if proposal.kind == "person" { Text(proposal.name) }
                    if !proposal.text.isEmpty { Text(proposal.text).textSelection(.enabled) }
                    Text(Self.origin(proposal.proposed, proposal.from)).font(.caption).foregroundStyle(Color.textSecondary)
                    if let about = Self.about(proposal, in: content) {
                        Text(about).font(.caption).foregroundStyle(Color.textSecondary)
                    }
                    HStack(spacing: Design.Space.s8) {
                        Button("Confirm…") { confirm(proposal, about: Self.about(proposal, in: content)) }
                        Button("Dismiss") { change { await $0.dismissProposal(proposal.id) } }
                    }
                    .buttonStyle(.bordered)     // two in one row: each takes only its own click
                    .controlSize(.small)
                }
            }
        } header: {
            Text("To confirm")
        } footer: {
            Text("\(target.instance) proposed these. No reply uses them until you confirm.")
                .foregroundStyle(Color.textSecondary)
        }
    }

    /// What confirming the proposal would replace or answer, while that is still there.
    private static func about(_ proposal: GroupContext.Proposal, in content: GroupContext) -> String? {
        if let decision = content.decisions.first(where: { $0.id == proposal.about }) {
            return String(localized: "Replaces: \(decision.text)")
        }
        return content.questions?.first(where: { $0.id == proposal.about }).map { String(localized: "Answers: \($0.text)") }
    }

    private func proposalLabel(_ proposal: GroupContext.Proposal) -> LocalizedStringKey {
        switch proposal.kind {
        case "person": "Person"
        case "question": "Open question"
        default: "Decision"
        }
    }

    private func confirm(_ proposal: GroupContext.Proposal, about: String?) {
        let kind: GroupEntryKind
        let title: LocalizedStringKey
        switch proposal.kind {
        case "person": (kind, title) = (.person, "Confirm a Person")
        case "question": (kind, title) = (.question, "Confirm an Open Question")
        default: (kind, title) = (.decision, "Confirm a Decision")
        }
        writing = Writing(title: title, kind: kind, text: proposal.text, name: proposal.name,
                          reference: about, confirming: true) { context, text, name in
            await context.acceptProposal(proposal.id, text: text, name: kind == .person ? name : nil)
        }
    }

    func questionsSection(_ questions: [GroupContext.Question]) -> some View {
        Section {
            ForEach(questions) { question in
                HStack(alignment: .firstTextBaseline, spacing: Design.Space.s8) {
                    VStack(alignment: .leading, spacing: Design.Space.s4) {
                        Text(question.text).textSelection(.enabled)
                        Text(Self.origin(question.asked, question.from)).font(.caption).foregroundStyle(Color.textSecondary)
                    }
                    Spacer(minLength: 0)
                    actionsMenu(question.text) {
                        Button("Edit…", systemImage: "pencil") { writeQuestion(question) }
                        Button("Answer…", systemImage: "checkmark.circle") {
                            writing = Writing(title: "Answer the Question", reference: question.text) { context, text, _ in
                                await context.addDecision(text, about: question.id)
                            }
                        }
                        Button("Remove", systemImage: "minus.circle", role: .destructive) {
                            change { await $0.removeQuestion(question.id) }
                        }
                    }
                }
            }
            Button { writeQuestion(nil) } label: { Label("Add a Question", systemImage: "plus") }.rowTextButton()
        } header: {
            Text("Open questions")
        }
    }

    private func writeQuestion(_ question: GroupContext.Question?) {
        writing = Writing(title: question == nil ? "New Question" : "Edit the Question",
                          kind: .question, text: question?.text ?? "") { context, text, _ in
            if let question { await context.editQuestion(question.id, text) }
            else { await context.addQuestion(text) }
        }
    }

    func peopleSection(_ people: [GroupContext.Person]) -> some View {
        Section {
            ForEach(people) { person in
                HStack(alignment: .firstTextBaseline, spacing: Design.Space.s8) {
                    VStack(alignment: .leading, spacing: Design.Space.s4) {
                        Text(person.name)
                        if !person.note.isEmpty { Text(person.note).textSelection(.enabled) }
                        Text(Self.origin(person.added, person.from)).font(.caption).foregroundStyle(Color.textSecondary)
                    }
                    Spacer(minLength: 0)
                    Button { writePerson(person) } label: { Image(systemName: "pencil") }
                        .buttonStyle(.borderless).accessibilityLabel("Edit \(person.name)")
                    removeButton("Remove \(person.name)") { await $0.removePerson(person.id) }
                }
            }
            Button { writePerson(nil) } label: { Label("Add a Person", systemImage: "plus") }.rowTextButton()
        } header: {
            Text("People")
        }
    }

    private func writePerson(_ person: GroupContext.Person?) {
        writing = Writing(title: person == nil ? "New Person" : "Edit the Person",
                          kind: .person, text: person?.note ?? "", name: person?.name ?? "") { context, text, name in
            if let person { await context.editPerson(person.id, name: name, note: text) }
            else { await context.addPerson(name: name, note: text) }
        }
    }

    func replacedSection(_ replaced: [GroupContext.ReplacedDecision], decisions: [GroupContext.Decision]) -> some View {
        Section {
            UXDisclosure {
                ForEach(replaced) { decision in
                    HStack(alignment: .firstTextBaseline, spacing: Design.Space.s8) {
                        VStack(alignment: .leading, spacing: Design.Space.s4) {
                            Text(decision.text).textSelection(.enabled)
                            Text(replacedCaption(decision, decisions: decisions, history: replaced)).font(.caption)
                        }
                        .foregroundStyle(Color.textSecondary)
                        Spacer(minLength: 0)
                        removeButton("Remove the replaced decision") { await $0.removeReplaced(decision.id) }
                    }
                }
            } label: {
                Text("Replaced decisions")
            }
        }
    }

    private func replacedCaption(_ decision: GroupContext.ReplacedDecision, decisions: [GroupContext.Decision],
                                 history: [GroupContext.ReplacedDecision]) -> String {
        let confirmed = Self.origin(decision.confirmed, nil)
        let replaced = Self.origin(decision.replaced, nil)
        if let newer = decisions.first(where: { $0.id == decision.by })?.text
            ?? history.first(where: { $0.id == decision.by })?.text {
            return String(localized: "Confirmed \(confirmed), replaced \(replaced) by: \(newer)")
        }
        return String(localized: "Confirmed \(confirmed), replaced \(replaced)")
    }
}
