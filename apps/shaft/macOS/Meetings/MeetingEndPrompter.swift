import AppKit
import Observation
import SHAFTKit
import SwiftUI
import os

/// Watches the recording under way for its end (`MeetingEndWatch`) and asks in the floating panel the suggestions use.
/// A call that closed, or the longest recording allowed, then stops and saves it unless the operator keeps it; silence
/// and a call SHAFT is unsure of only ask.
@MainActor
@Observable
final class MeetingEndPrompter {
    private(set) var question: MeetingEndQuestion?

    @ObservationIgnored private let recorder: MeetingRecorder
    @ObservationIgnored private let defaults: UserDefaults
    @ObservationIgnored private var watch: MeetingEndWatch?
    @ObservationIgnored private var started: Date?
    /// What the call apps were doing, read off the main thread: Core Audio takes some 35 ms to answer for every process.
    @ObservationIgnored private var calls: (at: Date, audio: (calls: [CallAudio], otherMicrophoneUser: Bool)?)?
    @ObservationIgnored private var readingCalls = false
    /// Set by a dev run's drive script: a question drawn as is.
    @ObservationIgnored private var pinned = false
    @ObservationIgnored private lazy var panel = MeetingPromptPanel { [unowned self] in
        NSHostingView(rootView: MeetingEndView(prompter: self))
    }
    private static let log = Logger(subsystem: "io.github.dgrassi1984.shaft", category: "meetings")

    init(recorder: MeetingRecorder, defaults: UserDefaults = .standard) {
        self.recorder = recorder
        self.defaults = defaults
    }

    func start() {
        recorder.onTick = { [weak self] in self?.check(at: $0) }
        followStop()
    }

    /// The question leaves with the recording, however it stopped.
    private func followStop() {
        withObservationTracking { _ = recorder.isRecording } onChange: { [weak self] in
            Task { @MainActor in
                guard let self else { return }
                if !self.recorder.isRecording, !self.pinned { self.show(nil) }
                self.followStop()
            }
        }
    }

    func check(at now: Date) {
        guard !pinned, case .recording(let start, let online) = recorder.phase else { return }
        if started != start {
            started = start
            watch = MeetingEndWatch(started: start)
            calls = nil
        }
        let rules = MeetingEndRules(defaults: defaults)
        var audio: (calls: [CallAudio], otherMicrophoneUser: Bool)?
        if online, rules.stopsWhenCallEnds {
            // An answer that is late says nothing about now.
            if let calls, now.timeIntervalSince(calls.at) <= Self.freshCalls { audio = calls.audio }
            readCalls()
        }
        var reason = watch?.sample(level: recorder.decibels, calls: audio?.calls,
                                   otherMicrophoneUser: audio?.otherMicrophoneUser ?? false, rules: rules, at: now)
        if reason == .callEnded {
            // The answer used is about a second old: look once more, now, in case the call has just come back.
            let last = MeetingCallDetector.callAudio()
            reason = watch?.sample(level: recorder.decibels, calls: last?.calls,
                                   otherMicrophoneUser: last?.otherMicrophoneUser ?? false, rules: rules, at: now)
        }
        show(watch?.question)
        guard let reason else { return }
        Self.log.info("recording stopped by itself: \(reason.rawValue, privacy: .public)")
        // At once, not in a task: nothing can keep this recording, or start another, in between.
        recorder.end(because: reason)
    }

    private static let freshCalls: TimeInterval = 3

    private func readCalls() {
        guard !readingCalls else { return }
        readingCalls = true
        Task {
            let asked = Date()
            let audio = await Task.detached(priority: .userInitiated) { MeetingCallDetector.callAudio() }.value
            calls = (asked, audio)
            readingCalls = false
        }
    }

    func keep() {
        Self.log.info("recording kept after \(self.question?.kind ?? "-", privacy: .public)")
        watch?.keep()
        pinned = false
        show(nil)
    }

    func stop() {
        pinned = false
        show(nil)
        recorder.end()
    }

    private func show(_ next: MeetingEndQuestion?) {
        guard next != question else { return }
        let changed = next?.kind != question?.kind
        question = next
        guard changed else { return }
        if let next {
            Self.log.info("recording asks: \(next.kind, privacy: .public)")
            panel.present()
        } else {
            panel.close()
        }
    }

    #if DEBUG
    func pin(_ question: MeetingEndQuestion?) {
        pinned = question != nil
        show(question)
    }
    #endif
}

struct MeetingEndView: View {
    let prompter: MeetingEndPrompter

    var body: some View {
        HStack(alignment: .top, spacing: 12) {
            Image(systemName: "stop.circle.fill")
                .font(.system(size: 30))
                .foregroundStyle(.white, .red)
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 4) {
                Text(prompter.question?.headline ?? "")
                    .font(.headline)
                    .fixedSize(horizontal: false, vertical: true)
                Text(prompter.question?.detail ?? "")
                    .font(.subheadline)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
                if let stopsAt = prompter.question?.stopsAt {
                    HStack(spacing: 4) {
                        Text("Stops in")
                        Text(timerInterval: Date.now...max(.now, stopsAt), countsDown: true).monospacedDigit()
                    }
                    .font(.subheadline.weight(.medium))
                }
                HStack(spacing: 8) {
                    Spacer()
                    Button(prompter.question?.keepTitle ?? "Keep Recording") { prompter.keep() }
                        .keyboardShortcut(.cancelAction)
                    Button("Stop Now") { prompter.stop() }
                        .buttonStyle(.borderedProminent)
                        .tint(.red)
                }
                .controlSize(.regular)
                .padding(.top, 6)
            }
        }
        .padding(14)
        .frame(width: 360, alignment: .leading)
        .glassEffect(.regular, in: RoundedRectangle(cornerRadius: Design.Radius.chip, style: .continuous))
        .accessibilityElement(children: .contain)
        .accessibilityLabel(prompter.question?.headline ?? "")
    }
}
