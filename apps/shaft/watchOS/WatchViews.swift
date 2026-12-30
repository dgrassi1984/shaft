import MapKit
import SwiftUI

/// Record from the wrist or choose an instance to talk to.
struct InstanceListView: View {
    private enum Destination: Hashable {
        case meetings
        case talk(String)
    }

    @Environment(WatchModel.self) private var model
    @State private var path: [Destination] = []

    var body: some View {
        NavigationStack(path: $path) {
            List {
                NavigationLink(value: Destination.meetings) {
                    VStack(alignment: .leading) {
                        Text("Record Meeting")
                        MeetingElapsed(meetings: model.meetings)
                    }
                }
                ForEach(model.instances, id: \.self) { name in
                    NavigationLink(name, value: Destination.talk(name))
                }
                if let status = model.mailboxStatus {
                    Text(status).font(.footnote).foregroundStyle(.secondary)
                    if model.instances.isEmpty {
                        Button("Try again") { model.refreshInstances(retryMailbox: true) }
                    }
                }
                if model.loadingList && model.mailboxStatus == nil {
                    ProgressView()
                } else if model.listProblem != nil || (model.instances.isEmpty && model.mailboxStatus == nil) {
                    Text(model.listProblem ?? "Asking your iPhone…")
                        .font(.footnote)
                    if model.mailboxStatus == nil {
                        Button("Try again") { model.refreshInstances(retryMailbox: true) }
                    }
                }
            }
            .navigationTitle("SHAFT")
            .navigationDestination(for: Destination.self) { destination in
                switch destination {
                case .meetings: WatchMeetingView()
                case .talk(let name): TalkView(instance: name)
                }
            }
        }
        .sheet(isPresented: Binding(get: { model.meetings.offersMicrophone },
                                    set: { if !$0 { answerMicrophone(allow: false) } })) {
            ScrollView {
                VStack(spacing: 10) {
                    Image(systemName: "mic.fill").font(.title2).foregroundStyle(.red).accessibilityHidden(true)
                    Text("Record meetings from your wrist").font(.headline)
                    Text("SHAFT needs the microphone on this watch. It listens only while you record.")
                        .font(.footnote)
                        .foregroundStyle(.secondary)
                    Button("Continue") { answerMicrophone(allow: true) }.buttonStyle(.borderedProminent)
                    Button("Not Now") { answerMicrophone(allow: false) }
                }
                .multilineTextAlignment(.center)
            }
        }
        #if DEBUG
        .onChange(of: model.devOpen) { _, name in
            if let name { path = [.talk(name)] }
        }
        .onChange(of: model.devMeetingOpen, initial: true) { _, open in
            if open { path = [.meetings] }
        }
        #endif
    }

    private func answerMicrophone(allow: Bool) {
        guard model.meetings.offersMicrophone else { return }
        Task { await model.meetings.answerMicrophoneOffer(allow: allow) }
    }
}

private struct MeetingElapsed: View {
    let meetings: WatchMeetings

    var body: some View {
        if let started = meetings.started {
            HStack {
                Image(systemName: "record.circle.fill").foregroundStyle(.red)
                    .accessibilityHidden(true)
                Text(started, style: .timer)
                    .monospacedDigit()
                    .accessibilityLabel("Recording elapsed time")
                if meetings.interrupted {
                    Text("Paused").foregroundStyle(.orange)
                }
            }
            .font(.footnote)
        }
    }
}

private struct WatchMeetingView: View {
    @Environment(WatchModel.self) private var model
    @AppStorage(MeetingEndRules.longestKey) private var longestHours = MeetingEndRules.defaultLongestHours
    @State private var deleting: WatchMeetings.Pending?

    var body: some View {
        let meetings = model.meetings
        List {
            if meetings.started != nil {
                if let question = meetings.question {
                    Section {
                        VStack(alignment: .leading, spacing: 4) {
                            Text(question.headline).font(.headline)
                            if let stopsAt = question.stopsAt {
                                let now = Date.now
                                Text(timerInterval: now...max(now, stopsAt), countsDown: true)
                                    .monospacedDigit()
                                    .font(.footnote.weight(.semibold))
                                    .foregroundStyle(.red)
                            }
                            Text(question.detail)
                                .font(.footnote)
                                .foregroundStyle(.secondary)
                        }
                        Button(question.keepTitle) { meetings.keepRecording() }
                        Button("Stop Recording", role: .destructive) { meetings.stop() }
                    }
                }
                MeetingElapsed(meetings: meetings)
                TimelineView(.periodic(from: .now, by: 0.2)) { _ in
                    ProgressView(value: Double(meetings.level)).accessibilityLabel("Microphone level")
                }
                Button("Stop", systemImage: "stop.fill", role: .destructive) { meetings.stop() }
            } else {
                Button("Record", systemImage: "mic.fill") {
                    Task { await meetings.start(stopping: model.speaker) }
                }
                .disabled(meetings.starting)
                Picker("Longest recording", selection: $longestHours) {
                    ForEach(MeetingEndRules.longestChoices, id: \.self) { hours in
                        Text(MeetingEndRules.longestTitle(hours)).tag(hours)
                    }
                }
            }
            if let stopped = meetings.stoppedBecause {
                Text(stopped.said)
                    .font(.footnote)
                    .foregroundStyle(.secondary)
            }
            Text("Tell the people in the meeting that you are recording.")
                .font(.footnote)
                .foregroundStyle(.secondary)
            if let problem = meetings.problem {
                Text(problem).font(.footnote).foregroundStyle(.orange)
            }
            if !meetings.pending.isEmpty {
                Section("Pending Recordings") {
                    ForEach(meetings.pending) { item in
                        VStack(alignment: .leading, spacing: 8) {
                            Text(item.started?.formatted(date: .abbreviated, time: .shortened) ?? item.id)
                                .font(.footnote)
                            TimelineView(.periodic(from: .now, by: 1)) { _ in
                                switch meetings.state(of: item) {
                                case .waiting: Text("Waiting for your iPhone.")
                                case .sending(let progress): ProgressView(value: progress) { Text("Sending…") }
                                case .delivered: Text("On your iPhone. Open SHAFT there if it stays here.")
                                case .failed(let message): Text(message).foregroundStyle(.orange)
                                }
                            }
                            .font(.footnote)
                            Button("Send Again") { meetings.sendAgain(item) }
                                .disabled(!meetings.canSendAgain(item))
                            Button("Delete", role: .destructive) { deleting = item }
                        }
                    }
                }
            }
        }
        .navigationTitle("Meetings")
        .confirmationDialog("Delete this recording?", isPresented: Binding(
            get: { deleting != nil }, set: { if !$0 { deleting = nil } }
        ), titleVisibility: .visible, presenting: deleting) { item in
            Button("Delete", role: .destructive) { meetings.delete(item) }
        }
    }
}

/// The open conversation: whose turn it is, and End.
private struct WatchConversationView: View {
    let instance: String
    @Environment(WatchModel.self) private var model

    var body: some View {
        let voice = model.voice
        VStack(alignment: .leading, spacing: 6) {
            if voice.paused {
                Label("Paused", systemImage: "pause.fill")
                Button("Resume", systemImage: "mic.fill") {
                    Task { await voice.resume() }
                }
                .disabled(voice.reopening)
            } else if voice.reopening {
                Label("Opening the microphone…", systemImage: "ellipsis")
            } else {
                switch voice.state {
                case .listening: Label("Listening…", systemImage: "mic.fill").foregroundStyle(.green)
                case .hearing: Label("You're talking…", systemImage: "waveform").foregroundStyle(.green)
                case .understanding: Label("Writing it down…", systemImage: "ellipsis")
                case .waiting: Label("\(instance) is thinking…", systemImage: "ellipsis")
                case .speaking:
                    if voice.hearsOverReply {
                        Label("\(instance) is speaking. Talk to interrupt.", systemImage: "speaker.wave.2.fill")
                    } else {
                        Label("\(instance) is speaking…", systemImage: "speaker.wave.2.fill")
                        Button("Interrupt", systemImage: "hand.raised.fill") { voice.interrupt() }
                    }
                }
            }
            if voice.phoneSilent {
                Label(voice.full ? "Your iPhone isn't answering. What you said is kept, but nothing more until it answers."
                          : "Your iPhone isn't answering. Go on: what you say is kept and sent when it does.",
                      systemImage: "iphone.slash")
                    .font(.caption2).foregroundStyle(.orange)
            }
            if let said = voice.said {
                Text(said).font(.caption2).foregroundStyle(.secondary)
            }
            Button("End", systemImage: "xmark", role: .destructive) { voice.end() }
        }
        .font(.footnote)
    }
}

/// One instance, two ways to talk to it: a conversation that keeps listening after each reply, or the watch's dictation
/// for one message. The reply shows below and is read aloud.
struct TalkView: View {
    let instance: String
    @Environment(WatchModel.self) private var model

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 10) {
                if model.voice.isOpen {
                    WatchConversationView(instance: instance)
                } else {
                    Button { Task { await model.voice.start(instance) } } label: {
                        Label("Conversation", systemImage: "waveform").frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(model.meetings.recordingAudio || model.voice.starting)
                    TextFieldLink(prompt: Text("Speak to \(instance)")) {
                        Label("Dictate", systemImage: "mic.fill").frame(maxWidth: .infinity)
                    } onSubmit: { text in
                        if !model.meetings.recordingAudio { model.send(text, to: instance) }
                    }
                    .disabled(model.meetings.recordingAudio || model.voice.starting)
                }
                if let problem = model.voice.problem {
                    Text(problem).font(.footnote).foregroundStyle(.orange)
                }
                if model.meetings.recordingAudio {
                    Text("Stop recording to talk or play replies.").font(.footnote).foregroundStyle(.secondary)
                }
                if let mailboxStatus = model.mailboxStatus {
                    Text(mailboxStatus).font(.footnote).foregroundStyle(.secondary)
                }
                status
            }
        }
        .navigationTitle(instance)
        .onAppear { model.talkOpened(instance) }
        .onDisappear { model.talkClosed(instance) }
        .onChange(of: model.meetings.recordingAudio) { _, recording in
            if recording { model.voice.end() } else { model.speakDeferred(instance) }
        }
    }

    /// Why the last check for the reply failed, while the watch goes on checking.
    @ViewBuilder private var checkProblem: some View {
        if let problem = model.checkProblem[instance] {
            Text(problem).font(.caption2).foregroundStyle(.secondary)
        }
    }

    @ViewBuilder private var status: some View {
        switch model.phase(of: instance) {
        case .idle:
            if !model.meetings.recordingAudio, !model.voice.isOpen {
                Text("Conversation keeps listening after each reply. Dictate sends one message.").font(.footnote).foregroundStyle(.secondary)
            }
        case .sending(let text):
            Label("Sending…", systemImage: "arrow.up.circle")
                .font(.footnote)
            Text(text).font(.footnote).foregroundStyle(.secondary)
            checkProblem
        case .waiting(let said):
            HStack {
                ProgressView().frame(width: 20)
                Text("\(instance) is replying…").font(.footnote)
            }
            Text(said).font(.caption2).foregroundStyle(.secondary)
            checkProblem
            Button("Check again", systemImage: "arrow.clockwise") { model.loadLatest(instance) }
        case .reply(let reply):
            if !model.voice.isOpen, !reply.silent {
                HStack {
                    if model.speaker.speaking {
                        Button("Stop", systemImage: "stop.fill") { model.speaker.stop() }
                    } else {
                        Button("Play", systemImage: "play.fill") { model.speaker.speak(reply) }
                    }
                }
                .labelStyle(.iconOnly)
                .disabled(model.meetings.recordingAudio)
            }
            if !reply.text.isEmpty || reply.map == nil {
                Text(reply.text.isEmpty ? AttributedString("(no words in the reply)") : reply.screenText)
                    .font(.footnote)
                    .modifier(ReplyVisibility(reply: reply))
                    .id(reply.receiptTarget)
            }
            if let map = reply.map { WatchReplyMapView(map: map) }
            if let failure = reply.failure {
                Text(failure).font(.caption2).foregroundStyle(.orange)
            }
            if reply.receiptTarget != nil {
                if model.isRead(reply) {
                    Button("Read", systemImage: "checkmark") {}.disabled(true)
                } else {
                    Button("Mark as Read") { model.markRead(reply) }
                }
            }
        case .failed(let message, let retry):
            Text(message)
                .font(.footnote)
                .foregroundStyle(.orange)
            if retry {
                Button("Retry", systemImage: "arrow.clockwise") { model.retry(instance) }
            }
        }
    }
}


private struct WatchReplyMapView: View {
    let map: WatchMapPayload
    @Environment(\.openURL) private var openURL

    private func coordinate(_ point: MapCoordinate) -> CLLocationCoordinate2D {
        CLLocationCoordinate2D(latitude: point.latitude, longitude: point.longitude)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(map.title).font(.headline)
            if !map.points.isEmpty || map.stops.contains(where: { $0.coordinate != nil }) {
                Map(initialPosition: .automatic, interactionModes: []) {
                    if map.points.count > 1 {
                        MapPolyline(coordinates: map.points.map(coordinate))
                            .stroke(.blue, lineWidth: 3)
                    }
                    ForEach(map.stops.indices, id: \.self) { index in
                        if let point = map.stops[index].coordinate {
                            Annotation(map.stops[index].name, coordinate: coordinate(point)) {
                                Text("\(index + 1)")
                                    .font(.caption2.bold())
                                    .padding(4)
                                    .background(.blue, in: Circle())
                                    .foregroundStyle(.white)
                            }
                        }
                    }
                }
                .frame(height: 110)
                .allowsHitTesting(false)
                .accessibilityLabel(map.title)
            }
            ForEach(map.stops.indices, id: \.self) { index in
                let stop = map.stops[index]
                Text("\(index + 1). \(stop.name)").font(.footnote)
                if !stop.line.isEmpty {
                    Text(stop.line).font(.caption2).foregroundStyle(.secondary)
                }
            }
            if let url = URL(string: map.url) {
                Button("Open in Maps") { openURL(url) }
            }
        }
    }
}

private struct ReplyVisibility: ViewModifier {
    let reply: WatchReplyPayload
    @Environment(WatchModel.self) private var model
    @Environment(\.scenePhase) private var scenePhase
    @State private var visible = false

    func body(content: Content) -> some View {
        content
            .onScrollVisibilityChange(threshold: 0.01) { visible = $0 }
            .task(id: visible && scenePhase == .active) {
                guard !Task.isCancelled, visible, scenePhase == .active, !reply.text.isEmpty else { return }
                model.reportShown(reply)
            }
    }
}
