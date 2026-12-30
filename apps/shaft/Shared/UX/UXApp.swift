import Darwin
import SHAFTKit
import SwiftUI
import UserNotifications
#if os(iOS)
import AVFoundation
import CarPlay
import UIKit
#else
import AppKit
#endif

@MainActor
enum UXApp {
    static func mapsURL(_ url: URL) -> URL {
        #if os(iOS)
        if hasConnectedCar || AVAudioSession.sharedInstance().currentRoute.outputs.contains(where: { $0.portType == .carAudio }) {
            return MapLinks.fromHere(url)
        }
        #endif
        return url
    }

    private static var started = false
    private static var inFront = false
    private static var launchStart: TimeInterval?
    private static var firstScreen: (at: TimeInterval, surface: UXSurface?)?
    private static weak var client: APIClient?
    private static var checkedSession = false

    static func start() {
        guard !started else { return }
        started = true
        #if os(iOS)
        UXLog.shared.surface = UIDevice.current.userInterfaceIdiom == .pad ? .ipad : .iphone
        // A scene app is still "background" here whoever opened it: a launch by hand is told by its scene, which comes to
        // the front at once (openedAtOnce). A process the system warmed up began long before anyone asked for it.
        let begun = Date().timeIntervalSince1970
        let warmed = ProcessInfo.processInfo.environment["ActivePrewarm"] == "1"
        launchStart = warmed ? begun : processStart()
        for name in [UIScene.willEnterForegroundNotification, UIScene.didActivateNotification,
                     UIScene.didEnterBackgroundNotification] {
            NotificationCenter.default.addObserver(forName: name, object: nil, queue: .main) { note in
                let scene = note.object as? UIScene
                MainActor.assumeIsolated {
                    guard let scene else { return }
                    if name != UIScene.didEnterBackgroundNotification { openedAtOnce(since: begun) }
                    let background = name == UIScene.didEnterBackgroundNotification
                    if let car = scene as? CPTemplateApplicationScene {
                        carVisibility(car, inFront: !background)
                    } else if scene.session.role == .windowApplication {
                        if background { phoneActive(false) }
                        else if name == UIScene.didActivateNotification { phoneActive(true) }
                    }
                }
            }
        }
        #else
        UXLog.shared.surface = .mac
        launchStart = processStart()
        #endif
        UXLog.shared.background()
        UXPointer.start()
    }

    static func updateSession(_ session: SHAFTSession?) {
        let next = session.flatMap { $0.isPaired && !$0.isDemo ? $0.store?.client : nil }
        guard !checkedSession || client !== next else { return }
        checkedSession = true
        client = next
        UXLogControl.shared.attach(client: next)
    }

    static func screenDrawn(surface: UXSurface? = nil) {
        guard launchStart != nil, firstScreen == nil else { return }
        firstScreen = (Date().timeIntervalSince1970, surface)
        recordLaunch()
    }

    private static func recordLaunch() {
        guard inFront, let launchStart, let firstScreen else { return }
        self.launchStart = nil
        let elapsed = firstScreen.at - launchStart
        guard (0...60).contains(elapsed), Date().timeIntervalSince1970 - launchStart <= 60 else { return }
        UXLog.shared.record(.wait, "launch", ms: Int(elapsed * 1000), surface: firstScreen.surface)
    }

    private static func processStart() -> TimeInterval? {
        var mib: [Int32] = [CTL_KERN, KERN_PROC, KERN_PROC_PID, getpid()]
        var info = kinfo_proc()
        var size = MemoryLayout.size(ofValue: info)
        let count = u_int(mib.count)
        guard sysctl(&mib, count, &info, &size, nil, 0) == 0, size == MemoryLayout.size(ofValue: info) else {
            return nil
        }
        let start = info.kp_proc.p_un.__p_starttime
        return Double(start.tv_sec) + Double(start.tv_usec) / 1_000_000
    }

    static func presence(_ present: Bool, surface: UXSurface? = nil) {
        guard inFront != present else {
            if present, let surface { UXLog.shared.foreground(on: surface) }
            return
        }
        inFront = present
        if present {
            if let surface { UXLog.shared.foreground(on: surface) }
            else { UXLog.shared.foreground() }
            recordLaunch()
        } else {
            UXLog.shared.background()
            #if os(iOS)
            guard UXLog.shared.isOn else { return }
            let background = BackgroundTask(name: "Interaction log")
            let send = Task {
                defer {
                    background.onExpiration = nil
                    background.end()
                }
                await UXLogControl.shared.sendNow()
            }
            background.onExpiration = { send.cancel() }
            #endif
        }
    }

    #if os(iOS)
    private static var opened = false

    private static func openedAtOnce(since begun: TimeInterval) {
        guard !opened else { return }
        opened = true
        if Date().timeIntervalSince1970 - begun > 3 { launchStart = nil }   // begun for a notification, opened later
    }

    private static var phoneInFront = false
    private static var cars: Set<ObjectIdentifier> = []
    static var hasConnectedCar: Bool { !cars.isEmpty }
    private static var visibleCars: Set<ObjectIdentifier> = []

    private static func phoneActive(_ active: Bool) {
        phoneInFront = active
        updatePresence()
    }

    static func carConnected(_ scene: CPTemplateApplicationScene) {
        cars.insert(ObjectIdentifier(scene))
        let state = scene.activationState
        if state == .foregroundActive || state == .foregroundInactive {
            visibleCars.insert(ObjectIdentifier(scene))
        }
        updatePresence()
    }

    static func carDisconnected(_ scene: CPTemplateApplicationScene) {
        cars.remove(ObjectIdentifier(scene))
        visibleCars.remove(ObjectIdentifier(scene))
        updatePresence()
    }

    private static func carVisibility(_ scene: CPTemplateApplicationScene, inFront: Bool) {
        if inFront { visibleCars.insert(ObjectIdentifier(scene)) }
        else { visibleCars.remove(ObjectIdentifier(scene)) }
        updatePresence()
    }

    private static func updatePresence() {
        if phoneInFront { presence(true, surface: UXLog.shared.surface) }
        else if !cars.isDisjoint(with: visibleCars) { presence(true, surface: .carplay) }
        else { presence(false) }
    }
    #endif

    nonisolated static func notification(_ content: UNNotificationContent, action identifier: String) {
        guard UXLog.shared.isOn, identifier != UNNotificationDismissActionIdentifier else { return }
        let info = content.userInfo
        let kind: UXWord
        if MeetingEndNotification.isCategory(content.categoryIdentifier) || NotificationContent.meeting(from: info) != nil {
            kind = "meeting"
        } else if NotificationContent.approval(from: info) != nil {
            kind = "approval"
        } else if NotificationContent.reminder(from: info) != nil {
            kind = "reminder"
        } else if NotificationContent.contacts(from: info) {
            kind = "contacts"
        } else if info["question_file"] != nil {
            kind = "question"
        } else {
            kind = NotificationContent.instance(from: info) == nil ? "other" : "reply"
        }
        let action: UXWord
        if identifier == UNNotificationDefaultActionIdentifier ||
            (kind == "reminder" && identifier == ReminderNotification.chooseIdentifier) {
            action = "open"
        } else if kind == "approval" {
            action = switch ApprovalNotification.action(identifier) {
            case .approve: "approve"
            case .decline: "decline"
            case .overreach: "overreach"
            case nil: "other"
            }
        } else if kind == "reminder", let (act, _) = ReminderNotification.action(identifier) {
            action = act == .complete ? "done" : "snooze"
        } else if kind == "meeting" {
            action = switch MeetingEndNotification.action(identifier) {
            case .keep: "keep"
            case .stop: "stop"
            case nil: "other"
            }
        } else {
            action = kind == "question" && (identifier == "other" || identifier.hasPrefix("choice.")) ? "answer" : "other"
        }
        UXLog.shared.record(.notice, "notification", ["kind": .word(kind), "action": .word(action)])
    }
}


// A view in the root's drawing pass gives the launch timestamp after SwiftUI has laid out the screen.
#if os(iOS)
struct UXFirstDraw: UIViewRepresentable {
    func makeUIView(context: Context) -> Marker {
        let marker = Marker()
        marker.isOpaque = false
        return marker
    }

    func updateUIView(_ view: Marker, context: Context) {}

    final class Marker: UIView {
        override func draw(_ rect: CGRect) { UXApp.screenDrawn() }
    }
}
#else
struct UXFirstDraw: NSViewRepresentable {
    func makeNSView(context: Context) -> Marker { Marker() }

    func updateNSView(_ view: Marker, context: Context) {}

    final class Marker: NSView {
        override func draw(_ rect: NSRect) { UXApp.screenDrawn() }
    }
}
#endif
