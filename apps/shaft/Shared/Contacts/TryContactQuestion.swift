import SHAFTKit
import SwiftUI

struct TryContactQuestion: View {
    let contact: Contact
    let client: APIClient
    @State private var question = ""
    @State private var trial: ContactTrial?
    @State private var error: String?
    @State private var trying = false

    private var trimmed: String { question.trimmingCharacters(in: .whitespacesAndNewlines) }

    var body: some View {
        Section {
            TextField("Question", text: $question, axis: .vertical)
                .lineLimit(1...4)
                .disabled(trying)
                .onChange(of: question) {
                    trial = nil
                    error = nil
                }
            Button("Try Question") { Task { await run() } }
                .disabled(trimmed.isEmpty || trimmed.unicodeScalars.count > 4_000 || trying)
            if trying { ProgressView("Trying question…") }
            if trimmed.unicodeScalars.count > 4_000 {
                Text("Use up to 4,000 characters for the question.").foregroundStyle(Color.warning)
            }
            if let trial {
                if let topic = trial.topic, let answer = trial.text {
                    Text("Topic: \(topic)").font(.subheadline).foregroundStyle(Color.textSecondary)
                    Text(verbatim: answer).textSelection(.enabled)
                } else {
                    Text("This message would wait for you.")
                    if let why = trial.why { Text(verbatim: why).foregroundStyle(Color.textSecondary) }
                }
            }
            if let error { Text(verbatim: error).foregroundStyle(Color.warning) }
        } header: {
            Text("Try a Question")
        } footer: {
            Text("Nothing is sent.").foregroundStyle(Color.textSecondary)
        }
        .listRowBackground(Color.elevated)
    }

    private func run() async {
        guard !trying else { return }
        trying = true
        trial = nil
        error = nil
        defer { trying = false }
        do {
            trial = try await client.tryContactQuestion(contact.id, text: trimmed).trial
            if trial == nil { error = String(localized: "The server did not return a result.") }
        } catch {
            self.error = APIError.from(error)?.message ?? error.localizedDescription
        }
    }
}
