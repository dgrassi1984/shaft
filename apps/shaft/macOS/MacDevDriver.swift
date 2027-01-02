#if DEBUG
import AppKit
import SHAFTKit
import SwiftUI
import WebKit

/// Debug builds only, with `SHAFT_DEV_DRIVE=<script>` (and `SHAFT_DEV_DIR`, MacDevSession): drives the app from a
/// script of steps, through the app's own event queue — the key and mouse events a person makes go through the same
/// menus, key equivalents, monitors and text views — so the Mac UI can be checked from a terminal. Each step is
/// logged to stdout ("drive: …"). One step per line, `#` for a comment:
///
///     activate                      bring the app to the front, and again before each capture
///     float                         keep the window above other apps' windows (shown, not in front)
///     open <instance>               show that chat
///     question <instance> <cid> <key>  open that chat on that question, as a row of Waiting for you does
///     thread <n>                    show the n-th thread (from 1) of the instance shown, as a click on its row
///     endit                         Archive in the chat's ⋯ → Archive thread, confirmed
///     endrow <n>                    Archive on the n-th thread's Archive Thread in the sidebar, confirmed
///     endrowlater <n>               the same, not waited for: the next steps see the sidebar while the end is asked
///     key <combo>                   return, shift+return, option+return, cmd+return, option+down, cmd+., slash, …
///     type <text>                   type the text, a key at a time
///     select <text>                 select <text> in the first message that shows it (as a selection made there)
///     drag <text>                   drag the mouse over it instead (the window must be in front to take it)
///     dragacross <a> | <b>          drag from <a> to <b>, which may be in different blocks of one message
///     contextmenu <text>            log the right-click menu of a message, its selection kept
///     rightclick <text>             right-click on <text> (the window in front): logs the menu, then closes it
///     linkclick <text>              click the link <text> in a message; cmdlinkclick holds Command (its own window)
///     unreaddoc <inst> <cid> <path> what a plain click on a document link in an Unread reply does
///     menu <title>                  pick the menu bar item with that title
///     button <title>                click the button with that title (accessibility title, or a toolbar item's tooltip)
///     clickat <x> <y>               a click at that point of the window (points from its bottom-left), as a person makes
///                                   it: for a SwiftUI button with no title AppKit sees (What's new at the sidebar's foot),
///                                   or a link in SwiftUI text (Unread's replies); cmdclickat holds Command
///     dragat <x1> <y1> <x2> <y2>   drag between two points from the window's bottom-left
///     webclick <x> <y>              a real click at that point of the page in the web view (from its top left)
///     attachment <n> click|drag     click the n-th attachment on screen (from 1), or drag it out: with
///                                   SHAFT_DEV_SAVE_DIR the file lands in that folder, and no system drag begins
///     focusat <x> <y>               give the keyboard to the view at that point, logging both (a click cannot, while the
///                                   window is not in front)
///     focusfield <placeholder>      give the keyboard to the text field with that placeholder, the toolbar's search too
///     pastefile <path>              paste that file into the composer, as a file copied in Finder
///     dropfile <x> <y> <path>       drop that file at that point of the window (points from its bottom-left) as a drag from
///                                   Finder does: logs every view there that takes drags, front first, and what the
///                                   one AppKit picks answered; no pointer moves, nothing comes to the front. dropimage
///                                   drops a .png's bytes and an address instead, as a browser does
///     archived <cid>                open that earlier chat of the chat shown
///     windows / shotwindow <title>  log the visible windows / draw the one with that title
///     in <title> / in main          act on the visible window whose title starts so (a pop out) from here on: button,
///                                   toolbarmenu, shot; or on the main window again
///     in sheet                      the same on that window's sheet (again: the confirmation on the sheet)
///     menus                         log the menu bar's titles, in order
///     tooltips                      log each titlebar/toolbar control's accessibility label and tooltip
///     docs                          show or hide the documents, without animation
///     doc <path>                    open that document in the documents
///     panel <kind>                  show the side panel on documents, artifacts or cycles
///     artifact <slug>               open that artifact in the side panel, as its card in the feed does
///     artifactdelete <slug>         delete that artifact from the open Artifacts panel, as after confirmation
///     contextpick <text> | <item>   pick an item of the right-click menu on <text>
///     fork <text>                  pick New Thread From Here on the message that shows <text>
///     retryunsent                   what Retry on the first not-sent message does
///     quicklook <path>              open a file as a file chip does (file preview sheet)
///     rows                          log the chat list's unread marks and the badge
///     threads                       log the shown instance's threads in sidebar order (pinned / movable) and its order
///     selecttext <doc> | <text>     open Select text over <text> (<doc>: the document it is from, or "")
///     cardopen <id>                 expand that pinned card
///     rowdrag <a> <b> [0…1]         drop row a of the sidebar (from 0) on row b, that far down it
///     sections                      log the shown instance's sidebar sections, their unread threads and their rows
///     group new|with|put|up|down|rename|delete|fold|thread …  the groups' commands (`group(_:state:)`)
///     cardfold                      fold the expanded card
///     cardclose <id>                close that pinned card
///     cardartifact <id>             make that pinned card an artifact and open it
///     cardundo                      undo the last card close while its status is showing
///     cardquote <id>                Reply with the whole pinned card
///     cardselect <id>               open Select text on that card (use sheetpick to quote a passage)
///     cardstate                     log pinned card ids, their open state, and the draft's card quote ids
///     sheetpick <text> | <item>     in the sheet's text, select <text> and pick an item of its right-click menu
///     toolbarmenu <item>            pick the item with that title in a toolbar item's menu (⋯), without opening it
///     sheetstate                    log what the sheet's text has selected
///     sheetdrag <text>              drag the mouse over <text> in the sheet's text (the window in front), log the result
///     hover <text>                  move the pointer over <text> in a message
///     until                         wait for the chat shown to have its feed; log how long it took
///     selection                     log what is selected in the message that has the keyboard
///     cleardraft                    empty the composer
///     layout                        log the width of each column, and what each split item is limited to
///     divider <width>               drag the inspector's divider so the inspector is that wide
///     state                         log the chat's draft, quotes, selection and focus
///     shot <name>                   screenshot of the window to $SHAFT_DEV_DIR/<name>.png
///     addinstance                   Settings → Instances → New Instance…: the wizard's instance steps
///     wizard [name <n>|model <m>|create|access [<row>]|cancel]  act on the wizard as its controls do (access: its
///                                   Access step, with that row ticked), then log where it is
///     deleteinstance <name>         Settings → Instances → Delete… once the name is typed (the loopback call)
///     statusitem <name>             the menu bar extra (Meeting) as drawn, to <name>.png
///     micalert switched|paused|silent|off   the floating word about the recording's microphone (after pretendrecording)
///     pretendrecording online|inperson|off [<seconds>]  the recorder's state as while recording, no capture, begun that
///                                   many seconds ago (0 if none: 3590 crosses the hour 10 s later): for drawing checks
///     suggestion calendar|calendarjoin|call|off [| <name>]  the meeting suggestion panel with a made-up meeting (calendarjoin: with a Meet link) or call (kept up
///                                   until off), drawn to <name>.png when a name is given
///     fakecall <app> [in] [out]|other|none|off  what the end of a recording takes the call apps to be doing
///     endquestion callended|maybe|silence|longest|keep|stop|state|off [| <name>]  the panel shown when a meeting being
///                                   recorded seems over: drawn as is, answered, or only said; to <name>.png when named
///     micapps                       log every process Core Audio lists (input/output running) and the call apps found
///     titledetails <name>           the chat title's popover for the chat shown, drawn on its own to <name>.png
///     modelpicker <name>            the composer's model picker for the chat shown, drawn on its own to <name>.png
///     setmodel <model> | <effort> | once|chat   what Use in that picker does (an empty model takes the pick back)
///     reopen                        Reopen on the archived thread shown
///     close / notify <instance>     close the window / act as a click on a notification about <instance>
///     nofocus                       take the keyboard from whatever has it
///     capture <name>                the window as the screen shows it (with a terminal that answers, see the step)
///     capturewindow <title> | <name>  the same for another window (Settings)
///     cowork on|off|state|tap|esc  toggle Co-work, log its state, tap Talk, or fire the registered cancel hotkey
///     appearance light|dark         draw the app in that appearance (the system's stays as it is)
///     pref <key> <value>            a preference (an @AppStorage key, such as appearance.font serif) for this run only:
///                                   in memory, never written to the app's saved preferences
///     contact <id>                  open Contacts in the main window with that contact's conversation pushed
///     contacts pane|invite|paste|accept <link>|detail [id]|topic [id]|compare [id]|share [id]
///                                   open Contacts and optionally a sheet, without pressing a write action
///     work                          open Work in the main window
///     workdetail <id>|<inst> <id>|<n>|routines|upkeep|cycle
///                                   open Work and show that work's detail (1-based index, work id, routines or upkeep)
///     settingsshot <pane> | <name>  the Settings window on that pane (general, appearance, notifications, permissions, instances,
///                                   server, supervisor, serverKeys, device), drawn off screen at 760×560 to <name>.png
///                                   (SHAFT_DEV_SETTINGS_HEIGHT sets a taller window); instancesettingsshot <instance>
///                                   <pane> | <name> the same for an instance's settings
///     blocks                        log each code block and table: its frame and how wide its text is
///     scrollblock <n> <x>           scroll the n-th block sideways to x
///     wheelblock <n> <dx> <dy>      a wheel gesture over the n-th block's text; logs where the block and the feed went
///     earlier                       what "Show the N earlier messages" does in the chat shown
///     scrollfeed <dy> <n>           <n> wheel events of <dy> points, a frame apart, on the feed; logs the time taken
///     swipefeed <dy> <n>            a trackpad swipe on the feed: <n> finger events of <dy> points, then momentum
///     feedgeom                      log where the feed is scrolled, how tall it is, and whether what is on screen of it
///                                   draws anything (a chat that opens blank until scrolled draws nothing)
///     feedwatch <seconds>           sample the feed's scroll position and height a frame apart; log whether they settle,
///                                   and how many moves the feed made
///     feedblank <n>                 go to the feed's end and take its next <n> scroll views for blank ones: it is made anew
///                                   with every row built, twice at most
///     feedmute <on|off>             take the last row's marker for silent: a landing must still settle
///     latest                        what a click on "↓ Latest" or "↓ New below" does
///     eventcard <event id> | <name>  that event's popover in the Calendar, drawn on its own to <name>.png
///     dictation                     log the dictation last started (the composer's, a Reply card's, a comment's), else the
///                                   composer's: idle, starting, listening, downloading; and the draft
///     dictationwait <phase> <seconds>  wait up to <seconds> for that dictation to reach <phase>
///     voicestate                    log the voice session on screen (VoiceDebug.current): state, transcript, the
///                                   sentence spoken, status line, substitution, last delay, muted
///     voicewait <state> <seconds>   wait up to <seconds> for the voice session to reach <state> (listening,
///                                   userTalking, thinking, speaking, ended, idle); logs it reached or timed out
///     sharewindow <instance> | <title>  share the first window whose title starts so with the instance, as the sheet does
///     sharestate                    log what is shared, whether it is paused, and where the outline is drawn
///     sharestop                     what Stop on the sharing panel does
///     sharesheet <instance> | <name>  the Share a Window sheet drawn off screen, as settingsshot does
///     maccommands choose <instance> ask|free|off  what the choice in Settings → Commands does (no Touch ID in a dev run)
///     maccommands until <text>      wait up to 60 s for a running command that contains <text>; `until off` for the
///                                   permission to go (turned off from another device)
///     maccommands stop|stopall|state|offer  stop the running commands one by one; Stop Everything; log what is allowed
///                                   and the runs; what pairing with a pasted link does, so the one-time offer shows
///     wait <seconds>
///     quit
@MainActor
enum MacDevDriver {
    /// `group new <name>`, `group with <n> <name>` (a new group holding the nth thread), `group put <n> <g>` (the nth
    /// thread in the gth group, 0 for none), `group up|down|delete|fold|thread|context <g>`, `group rename <g> <name>`, `group decide <text>`: what the
    /// sidebar's commands do, on the shown instance, counting from 1.
    private static func group(_ rest: String, state: MacState) async {
        guard let store = state.store, let name = state.selection?.instance, let list = store.threads(name) else {
            return log("group: no instance shown")
        }
        let (verb, args) = split(rest)
        let (first, second) = split(args)
        let groups = list.groups ?? [], n = (Int(first) ?? 0) - 1
        let chosen = groups.indices.contains(n) ? groups[n] : nil
        let thread = list.threads.indices.contains(n) ? list.threads[n].id : nil
        var refused: APIError?
        switch verb {
        case "new": refused = await store.createGroup(name, title: args)
        case "with": if let thread { refused = await store.createGroup(name, title: second, assigning: thread) }
        case "put":
            let target = (Int(second) ?? 0) - 1
            if let thread { refused = await store.assignThread(name, id: thread, group: groups.indices.contains(target) ? groups[target].id : nil) }
        case "up": if let chosen { refused = await store.moveGroup(name, id: chosen.id, by: -1) }
        case "down": if let chosen { refused = await store.moveGroup(name, id: chosen.id, by: 1) }
        case "rename": if let chosen { refused = await store.renameGroup(name, id: chosen.id, title: second) }
        case "delete": if let chosen { refused = await store.deleteGroup(name, id: chosen.id) }
        case "fold":
            if let chosen {
                let folded = ThreadGroupFolding.folded(name, .custom(chosen))
                ThreadGroupFolding.set(name, .custom(chosen), folded: !folded)
            }
        case "thread": if let chosen { await store.newThread(name, group: chosen.id) { state.open(ChatSelection(name, $0)) } }
        case "context": if let chosen { state.screen?.devContext = .init(instance: name, group: chosen.id) }
        case "decide": state.screen?.decide(args)
        default: log("group: unknown \(verb)")
        }
        if let refused { log("group: refused: \(refused.message)") }
    }

    private static func macCommands(_ rest: String, host: MacCommandHost) async {
        let (verb, args) = split(rest)
        switch verb {
        case "choose":
            let (instance, mode) = split(args)
            do { try await host.choose(MacCommandMode(rawValue: mode), for: instance) } catch { log("maccommands: refused: \(error)") }
        case "until":
            for _ in 0..<600 {
                if args == "off" ? !host.isOn : host.running.contains(where: { $0.command.contains(args) }) { break }
                try? await Task.sleep(for: .milliseconds(100))
            }
        case "stop": for run in host.running { host.stop(run.id) }
        case "stopall": await host.stopEverything()
        case "offer": MacCommandsOfferState.notePastedPairing()
        case "state": break
        default: return log("maccommands: unknown \(verb)")
        }
        log("maccommands: on \(host.isOn) connected \(host.isConnected) \(host.availability) "
            + host.grants.sorted { $0.key < $1.key }.map { "\($0.key)=\($0.value.rawValue)" }.joined(separator: " ")
            + " problem \(host.problem ?? "-")")
        for run in host.runs.prefix(8) { log("  \(run.state.rawValue) \(run.exit.map(String.init) ?? "-") \(run.command.prefix(60))") }
    }

    /// The app's own key monitor ("/"), run before a combo is routed, as AppKit runs it for a queued event.
    static var delegateMonitor: ((NSEvent) -> NSEvent??)?

    static func start(state: MacState, model: AppModel, delegate: AppDelegate) {
        guard let path = ProcessInfo.processInfo.environment["SHAFT_DEV_DRIVE"], let dir = MacDevSession.directory,
              let script = try? String(contentsOfFile: path, encoding: .utf8) else { return }
        let steps = script.split(separator: "\n").map { $0.trimmingCharacters(in: .whitespaces) }
            .filter { !$0.isEmpty && !$0.hasPrefix("#") }
        Task {
            try? await Task.sleep(for: .seconds(4))
            for step in steps {
                let (verb, rest) = split(step)
                if verb == "contacts", split(rest).0 == "accept" {
                    log("contacts accept")
                } else {
                    log("\(verb) \(rest)")
                }
                await run(verb, rest, state: state, model: model, delegate: delegate, dir: dir)
                try? await Task.sleep(for: .milliseconds(700))
            }
            log("done")
        }
    }

    static func log(_ text: String) {
        print("drive: \(Date().formatted(.dateTime.hour().minute().second().secondFraction(.fractional(2)))) \(text)")
        fflush(stdout)
    }

    private static func split(_ step: String) -> (String, String) {
        guard let space = step.firstIndex(of: " ") else { return (step, "") }
        return (String(step[..<space]), String(step[step.index(after: space)...]))
    }

    /// The voice session on screen, as `voicestate` logs it.
    private static func voiceState() -> String {
        guard let voice = VoiceDebug.current else { return "voice: no session on screen" }
        let spoken = voice.speaking.map { "\(String(reflecting: $0.text))\($0.isStatus ? " (status)" : "")" } ?? "-"
        let delay = voice.latency.map { String(format: "%.2f s", $0) } ?? "-"
        return "voice: instance=\(voice.instance) language=\(voice.language.rawValue) state=\(voice.state.rawValue) "
            + "transcript=\(String(reflecting: voice.transcript)) speaking=\(spoken) "
            + "status=\(String(reflecting: voice.statusLine)) substitution=\(voice.voiceSubstitution.map { String(reflecting: $0) } ?? "-") "
            + "latency=\(delay) muted=\(voice.muted)"
    }

    private static var window: NSWindow? {
        if let target, target.isVisible { return target }
        return NSApp.windows.first { $0.identifier?.rawValue.hasPrefix(MacRoot.windowID) == true && $0.isVisible }
    }

    /// The window `in <title>` chose, instead of the main one.
    private static weak var target: NSWindow?

    // swiftlint:disable:next cyclomatic_complexity function_body_length
    private static func run(_ verb: String, _ rest: String, state: MacState, model: AppModel, delegate: AppDelegate,
                            dir: URL) async {
        switch verb {
        case "in":
            if rest == "main" {
                target = nil
                return log("in the main window")
            }
            if rest == "sheet" {            // the sheet on that window; again, the dialog on the sheet
                guard let sheet = window?.attachedSheet else { return log("no sheet") }
                target = sheet
                return log("in the sheet")
            }
            guard let other = NSApp.windows.first(where: { $0.isVisible && $0.title.hasPrefix(rest) }) else {
                return log("no window \"\(rest)\"")
            }
            target = other
            log("in window \"\(other.title)\"")
        case "activate":
            NSApp.activate(ignoringOtherApps: true)
            window?.makeKeyAndOrderFront(nil)
            keepFront = true
            await comeToFront()
        case "float":
            // Above other apps' windows (not in front: the operator keeps working), so the chat shows and polls.
            window?.level = .floating
            window?.orderFrontRegardless()
        case "open":
            state.open(rest)
        case "question":
            // What a question's row in Waiting for you does (`question <instance> <cid> <key>`): the chat opens and
            // scrolls to it; the chat is opened here as `open` does, so the window is not brought forward.
            let parts = rest.split(separator: " ", maxSplits: 2).map(String.init)
            guard parts.count == 3 else { return log("question <instance> <cid> <key>") }
            let target = ChatTarget(instance: parts[0], cid: parts[1])
            model.openQuestion = QuestionFocus(chat: target, key: parts[2])
            state.open(ChatSelection(target.instance, target.ref))
        case "thread":
            guard state.place == .chat, let store = state.store, let name = state.selection?.instance,
                  let index = Int(rest), index > 0, let ids = store.threads(name)?.threads.map(\.id), ids.indices.contains(index - 1) else {
                return log("no thread \(rest) for the instance shown")
            }
            state.open(ChatSelection(name, .thread(ids[index - 1])))
        case "endit":
            // What Archive does in the chat's own ⋯ → Archive thread (a SwiftUI dialog a script cannot press).
            guard let screen = state.screen else { return log("no chat shown") }
            await screen.endConfirmed()
            log("endit: said=\(screen.chat.said ?? "-") error=\(screen.chat.actionError?.message ?? "-")")
        case "endrow":
            // What Archive does on the sidebar's Archive Thread of the n-th thread of the instance shown.
            guard state.place == .chat, let store = state.store, let name = state.selection?.instance,
                  let index = Int(rest), index > 0, let ids = store.threads(name)?.threads.map(\.id),
                  ids.indices.contains(index - 1) else {
                return log("no thread \(rest) for the instance shown")
            }
            let ended = ChatSelection(name, .thread(ids[index - 1]))
            if let next = await store.end(ended), state.selection == ended { state.open(next) }
        case "endrowlater":
            guard state.place == .chat, let store = state.store, let name = state.selection?.instance,
                  let index = Int(rest), index > 0, let ids = store.threads(name)?.threads.map(\.id),
                  ids.indices.contains(index - 1) else {
                return log("no thread \(rest) for the instance shown")
            }
            let ended = ChatSelection(name, .thread(ids[index - 1]))
            Task { @MainActor in
                let next = await store.end(ended)
                log("endrowlater: \(next == nil ? "not ended" : "ended")")
                if let next, state.selection == ended { state.open(next) }
            }
        case "wait":
            try? await Task.sleep(for: .seconds(Double(rest) ?? 1))
        case "key":
            key(rest)
        case "type":
            for character in rest { key(String(character), literal: true) }
        case "select":
            guard let (view, range) = find(rest) else { return log("no message shows \"\(rest)\"") }
            select(view, range)
        case "drag":
            guard let (view, range) = find(rest) else { return log("no message shows \"\(rest)\"") }
            drag(view, range)
        case "dragacross":
            let parts = rest.components(separatedBy: " | ")
            guard parts.count == 2, let (from, a) = find(parts[0]), let (to, b) = find(parts[1]) else {
                return log("no message shows \"\(rest)\"")
            }
            let (start, end) = (point(from, a.location), point(to, NSMaxRange(b) - 1, end: true))
            drag(from: start, to: end)
        case "rightclick":
            guard let (view, range) = find(rest) else { return log("no message shows \"\(rest)\"") }
            rightClick(view, range)
        case "linkclick", "cmdlinkclick":
            // A click on a link in a message. A window behind others takes no posted click, so the text view gets it
            // straight: `cmdlinkclick` as a Command-click's mouse down (its own window), `linkclick` as AppKit
            // follows a plain one.
            guard let (view, range) = find(rest) else { return log("no message shows \"\(rest)\"") }
            view.scrollRangeToVisible(range)
            let index = range.location + range.length / 2
            let at = point(view, index)
            guard let event = NSEvent.mouseEvent(with: .leftMouseDown, location: at,
                                                 modifierFlags: verb == "cmdlinkclick" ? .command : [],
                                                 timestamp: ProcessInfo.processInfo.systemUptime,
                                                 windowNumber: view.window?.windowNumber ?? 0, context: nil,
                                                 eventNumber: 0, clickCount: 1, pressure: 1),
                  let (link, _) = view.link(at: event) else { return log("no link at \"\(rest)\"") }
            log("link \(link)")
            if verb == "cmdlinkclick" {
                mouse(.leftMouseUp, at: at, in: view.window, flags: .command)   // the release its tracking waits for
                view.mouseDown(with: event)
            } else {
                view.clicked(onLink: link, at: index)
            }
        case "unreaddoc":
            // What a plain click on a document link in an Unread reply does (a script's click reaches no SwiftUI text
            // in a window behind others): <instance> <cid> <path>, the chat opens with the document in its panel.
            let parts = rest.split(separator: " ").map(String.init)
            guard parts.count == 3 else { return log("unreaddoc needs <instance> <cid> <path>") }
            UnreadScreen.openInChat(parts[2], chat: ChatTarget(instance: parts[0], cid: parts[1]), model: model)
        case "contextmenu":
            guard let (view, range) = find(rest) else { return log("no message shows \"\(rest)\"") }
            contextMenu(view, range)
        case "menu":
            guard let item = menuItem(rest, in: NSApp.mainMenu) else { return log("no menu item \"\(rest)\"") }
            // As it stands, without opening the menu: what a key equivalent finds too.
            log("menu item \"\(rest)\": key \(String(reflecting: item.keyEquivalent)) mask \(item.keyEquivalentModifierMask.rawValue) on \(item.isEnabled)")
            guard item.isEnabled else { return log("menu item \"\(rest)\" is off") }
            item.menu?.performActionForItem(at: item.menu?.index(of: item) ?? 0)
        case "button":
            guard let window, let button = control(rest, in: window.contentView?.superview ?? window.contentView) else { return log("no button \"\(rest)\"") }
            if button is NSButton { button.accessibilityPerformPress(); return }
            // A SwiftUI toolbar item has no action AppKit can press: a click at its centre, as a person makes it.
            let centre = button.convert(NSPoint(x: button.bounds.midX, y: button.bounds.midY), to: nil)
            logNextMenu("menu of \"\(rest)\"")                 // a toolbar Menu opens one
            mouse(.leftMouseDown, at: centre)
            mouse(.leftMouseUp, at: centre)
        case "webjs":
            // Script in the window's web view (a deck, an artifact): a window that is not in front gives its page no
            // clicks, and taking the front takes the operator's screen. What it returns is logged.
            func web(in view: NSView?) -> WKWebView? {
                guard let view else { return nil }
                return view as? WKWebView ?? view.subviews.lazy.compactMap { web(in: $0) }.first
            }
            // The main window's, else another window's (a document pop out edited in place).
            guard let page = web(in: window?.contentView)
                    ?? NSApp.windows.lazy.filter(\.isVisible).compactMap({ web(in: $0.contentView) }).first
            else { return log("no web view") }
            do {
                let result = try await page.callAsyncJavaScript(rest, contentWorld: .page)
                log("webjs \(result.map { String(describing: $0) } ?? "-")")
            } catch { log("webjs failed: \(error)") }
        case "webclick":
            // A real click (`isTrusted`) at a point of the page, from its top left: handed to the web view itself, since
            // a window that is not in front passes none on.
            func web(in view: NSView?) -> WKWebView? {
                guard let view else { return nil }
                return view as? WKWebView ?? view.subviews.lazy.compactMap { web(in: $0) }.first
            }
            let xy = rest.split(separator: " ").compactMap { Double($0) }
            guard xy.count == 2, let page = web(in: window?.contentView), let host = page.window else { return log("no web view") }
            let at = page.convert(NSPoint(x: xy[0], y: page.isFlipped ? xy[1] : page.bounds.height - xy[1]), to: nil)
            for type in [NSEvent.EventType.leftMouseDown, .leftMouseUp] {
                guard let event = NSEvent.mouseEvent(with: type, location: at, modifierFlags: [],
                                                     timestamp: ProcessInfo.processInfo.systemUptime,
                                                     windowNumber: host.windowNumber, context: nil, eventNumber: 0,
                                                     clickCount: 1, pressure: 1) else { return }
                if type == .leftMouseDown { page.mouseDown(with: event) } else { page.mouseUp(with: event) }
            }
        case "websnap":
            // A web view's own picture (a window's cached drawing leaves its out-of-process page blank).
            func web(in view: NSView?) -> WKWebView? {
                guard let view else { return nil }
                return view as? WKWebView ?? view.subviews.lazy.compactMap { web(in: $0) }.first
            }
            guard let page = web(in: window?.contentView)
                    ?? NSApp.windows.lazy.filter(\.isVisible).compactMap({ web(in: $0.contentView) }).first,
                  let image = try? await page.takeSnapshot(configuration: nil),
                  let tiff = image.tiffRepresentation, let rep = NSBitmapImageRep(data: tiff)
            else { return log("no web view to snap") }
            let url = dir.appending(path: "\(rest).png")
            try? rep.representation(using: .png, properties: [:])?.write(to: url)
            log("websnap \(url.path)")
        case "clickat", "cmdclickat":
            let xy = rest.split(separator: " ").compactMap { Double($0) }
            guard xy.count == 2 else { return log("\(verb) needs <x> <y>") }
            let flags: NSEvent.ModifierFlags = verb == "cmdclickat" ? .command : []
            mouse(.leftMouseDown, at: NSPoint(x: xy[0], y: xy[1]), flags: flags)
            mouse(.leftMouseUp, at: NSPoint(x: xy[0], y: xy[1]), flags: flags)
        case "attachment":
            func sources(in view: NSView?) -> [FileDragSource] {
                guard let view else { return [] }
                return (view as? FileDragSource).map { [$0] } ?? view.subviews.flatMap { sources(in: $0) }
            }
            let words = rest.split(separator: " ")
            let found = sources(in: window?.contentView).filter { !$0.visibleRect.isEmpty }
                .map { $0.convert(NSPoint(x: $0.bounds.midX, y: $0.bounds.midY), to: nil) }.sorted { $0.y > $1.y }
            guard words.count == 2, let n = Int(words[0]), found.indices.contains(n - 1) else {
                return log("attachment needs <n> click|drag, of \(found.count) on screen")
            }
            let at = found[n - 1]
            if words[1] == "drag" {
                // A real session would follow the operator's pointer and drop wherever it is.
                guard ProcessInfo.processInfo.environment["SHAFT_DEV_SAVE_DIR"] != nil else {
                    return log("attachment drag needs SHAFT_DEV_SAVE_DIR")
                }
                drag(from: at, to: NSPoint(x: at.x + 40, y: at.y))
            } else {
                mouse(.leftMouseDown, at: at)
                mouse(.leftMouseUp, at: at)
            }
        case "focusat":
            // A click in a window that is not key reaches a button, but gives no text view the keyboard.
            let xy = rest.split(separator: " ").compactMap { Double($0) }
            guard xy.count == 2, let window, let content = window.contentView else { return log("focusat needs <x> <y>") }
            let hit = content.hitTest(content.convert(NSPoint(x: xy[0], y: xy[1]), from: nil))
            log("at \(rest): \(hit.map { String(describing: type(of: $0)) } ?? "nothing")")
            window.makeFirstResponder(hit)
            log("first responder: \(window.firstResponder.map { String(describing: type(of: $0)) } ?? "-")")
        case "focusfield":
            func field(in view: NSView?) -> NSTextField? {
                guard let view else { return nil }
                if let text = view as? NSTextField, text.isEditable, text.placeholderString == rest { return text }
                return view.subviews.lazy.compactMap { field(in: $0) }.first
            }
            guard let window, let found = field(in: window.contentView?.superview) else { return log("no field \(rest)") }
            window.makeFirstResponder(found)
            log("first responder: \(window.firstResponder.map { String(describing: type(of: $0)) } ?? "-")")
        case "dragat":
            let parts = rest.split(separator: " ")
            let xy = parts.compactMap { Double($0) }
            guard parts.count == 4, xy.count == 4, xy.allSatisfy(\.isFinite) else {
                return log("dragat needs <x1> <y1> <x2> <y2>")
            }
            drag(from: NSPoint(x: xy[0], y: xy[1]), to: NSPoint(x: xy[2], y: xy[3]))
        case "state":
            let chat = state.screen?.chat
            log("place=\(state.place) chat=\(state.selection.map { [$0.instance, state.store?.resolve($0).seenID].compactMap { $0 }.joined(separator: "/") } ?? "-") archived=\(state.screen?.archived ?? false) draft=\(String(reflecting: chat?.draft.text ?? "")) quotes=\(chat?.draft.quotes.map(\.quote) ?? []) answers=\(chat?.draft.quotes.map(\.answer) ?? []) files=\(chat?.draft.attachments.map(\.name) ?? []) bytes=\(chat?.draft.attachments.map(\.bytes) ?? []) first=\(window?.firstResponder.map { String(describing: type(of: $0)) } ?? "-") said=\(chat?.said ?? "-") error=\(chat?.actionError?.message ?? "-") visibleChat=\(model.visibleChat.map { [$0.instance, $0.cid].compactMap { $0 }.joined(separator: "/") } ?? "-") docs=\(state.screen?.showDocuments ?? false) dock=\(NSApp.dockTile.badgeLabel ?? "-") window=[key \(window?.isKeyWindow ?? false) occluded \(!(window?.occlusionState.contains(.visible) ?? false)) active \(NSApp.isActive)] replying=\(chat?.feed?.reply != nil) feed=\(chat?.feed != nil) polling=\(chat?.isPolling ?? false) connection=\(String(describing: chat?.connection)) queued=\(chat?.content?.queued.count ?? -1) unsent=\(chat?.unsent.count ?? -1)")
        case "shot":
            shot(rest, dir: dir)
        case "addinstance":
            // Settings → Instances → New Instance… (a SwiftUI button a script cannot press): the wizard's instance steps.
            guard let session = model.session else { return log("no session") }
            delegate.setup.addInstance(session)
            log("addinstance: route=\(delegate.setup.route) step=\(delegate.setup.state.step) adding=\(delegate.setup.state.adding)")
        case "wizard":
            // `wizard` logs where the wizard is; `wizard name <n>` types the name; `wizard create`, `wizard model <m>`,
            // `wizard cancel` do what the step's controls do.
            let setup = delegate.setup
            let words = rest.split(separator: " ", maxSplits: 1).map(String.init)
            switch words.first {
            case "name": setup.edit { $0.instanceName = words.count > 1 ? words[1] : "" }
            case "model": setup.edit { $0.model = words.count > 1 ? words[1] : "" }
            case "create": setup.steps.createInstance(store: model.session?.store, setup: setup)
            case "access":
                setup.edit { $0.step = .access }
                if words.count > 1, let row = AccessRow(rawValue: words[1]) { setup.steps.accessChecked.insert(row) }
            case "cancel":                          // SetupWizard.cancelAdding: on the new instance once it exists
                if let name = setup.state.createdInstance { model.openChat = ChatTarget(instance: name) }
                if let session = model.session { setup.finishWizard(session) }
            default: break
            }
            try? await Task.sleep(for: .milliseconds(300))
            for _ in 0..<200 where setup.steps.busy { try? await Task.sleep(for: .milliseconds(50)) }
            log("wizard: route=\(setup.route) step=\(setup.state.step) adding=\(setup.state.adding) "
                + "name=\(setup.state.instanceName) operator=\(setup.state.operatorName) model=\(setup.state.model) "
                + "created=\(setup.state.createdInstance ?? "-") models=\(setup.steps.models?.choices.count ?? -1) "
                + "failure=\(setup.steps.creating.failure ?? setup.steps.loadingModels.failure ?? "-")")
        case "deleteinstance":
            // Settings → Instances → Delete… once the name is typed: the sheet's own call, through this Mac's loopback.
            guard let session = model.session, let keys = delegate.setup.serverKeys(for: session) else {
                return log("no session")
            }
            await keys.resolve()
            do {
                let answer = try await keys.localClient().deleteInstance(rest)
                await session.store?.refresh()
                log("deleteinstance: deleted=\(answer.deleted) archive=\(answer.archive ?? "-") "
                    + "now=\((session.store?.instances.map(\.name) ?? []) + (session.store?.paused.map(\.name) ?? []))")
            } catch {
                let api = APIError.from(error)
                if case .server(409, let refusal)? = api, refusal.code == "unsaved_documents",
                   let documents = refusal.documents {
                    log("deleteinstance: unsaved documents \(documents.map(\.path))")
                } else {
                    log("deleteinstance: failed \(api?.message ?? error.localizedDescription)")
                }
            }
        case "statusitem":
            // The menu bar extra is a window of its own (NSStatusBarWindow) that `shot` misses.
            guard let item = NSApp.windows.first(where: { String(describing: type(of: $0)).contains("StatusBar") }),
                  let view = item.contentView, let rep = view.bitmapImageRepForCachingDisplay(in: view.bounds) else {
                return log("no status item")
            }
            view.cacheDisplay(in: view.bounds, to: rep)
            let url = dir.appending(path: "\(rest).png")
            try? rep.representation(using: .png, properties: [:])?.write(to: url)
            log("statusitem \(Int(view.bounds.width))x\(Int(view.bounds.height)) \(url.path)")
        case "pretendrecording":
            let words = rest.split(separator: " ")
            let mode = words.first.map(String.init) ?? "off"
            delegate.meetings.pretendRecording(online: mode == "off" ? nil : mode == "online",
                                               elapsed: min(max(words.dropFirst().first.flatMap { TimeInterval($0) } ?? 0, 0), 86_400))
            log("recording=\(delegate.meetings.isRecording) since=\(delegate.meetings.recordingStarted.map { "\($0)" } ?? "-")")
        case "micalert":
            let alert: MeetingMicrophoneAlert? = switch rest {
            case "switched": .switched(to: "MacBook Pro Microphone", why: "AirPods disconnected.")
            case "paused": .paused("Nothing is being recorded: no microphone is connected. Connect or choose another microphone; the missing time becomes a gap.")
            case "silent": .silent("AirPods")
            default: nil
            }
            delegate.meetings.pinMicrophoneAlert(alert)
            log("micalert=\(delegate.meetings.microphoneAlert.map { "\($0)" } ?? "-")")
        case "fakecall":
            // `<app> in out`, `<app> out`, `other`, `none` (no app uses audio) or `off` (Core Audio again).
            let words = rest.split(separator: " ").map(String.init)
            let app = CallApp.of(bundleID: "us.zoom.xos")!
            MeetingCallDetector.pretendCall = switch words.first ?? "off" {
            case "off": nil
            case "none": ([], false)
            case "other": ([], true)
            default: ([CallAudio(name: app.name, hold: CallWatch.appHold, input: words.contains("in"),
                                 output: words.contains("out"))], false)
            }
            log("fakecall \(rest)")
        case "endquestion":
            MeetingPromptPanel.underDesktop = true
            let parts = rest.components(separatedBy: " | ")
            switch parts[0] {
            case "keep": delegate.meetingEnd.keep()
            case "stop": delegate.meetingEnd.stop()
            case "callended": delegate.meetingEnd.pin(.callEnded(app: "Zoom", stopsAt: Date().addingTimeInterval(45)))
            case "maybe": delegate.meetingEnd.pin(.callMaybeEnded(app: "Safari"))
            case "silence": delegate.meetingEnd.pin(.silence)
            case "longest": delegate.meetingEnd.pin(.longest(stopsAt: Date().addingTimeInterval(540)))
            case "off": delegate.meetingEnd.pin(nil)
            default: break       // `state`: only said
            }
            log("question=\(delegate.meetingEnd.question.map { "\($0)" } ?? "-") recording=\(delegate.meetings.isRecording) stopped=\(delegate.meetings.stoppedBecause?.rawValue ?? "-")")
            if parts.count == 2 { await capturePanel(titled: MeetingPromptPanel.title, as: parts[1], dir: dir) }
        case "micapps":
            log("audio processes: " + MeetingCallDetector.describeAll().joined(separator: "; "))
            log("call apps holding the microphone: \(MeetingCallDetector.appsHoldingMicrophone().map(\.name))")
        case "suggestion":
            let parts = rest.components(separatedBy: " | ")
            let prompts = delegate.meetingPrompts
            MeetingPromptPanel.underDesktop = true
            switch parts[0] {
            case "calendar", "calendarjoin":
                prompts.pinned = true
                prompts.show(.calendar(UpcomingMeeting(key: "dev", title: "Weekly sync with Ada",
                                                       start: Date().addingTimeInterval(60),
                                                       end: Date().addingTimeInterval(1860), account: "work",
                                                       joinUrl: parts[0] == "calendarjoin"
                                                           ? "https://meet.google.com/abc-defg-hij" : nil)))
            case "call":
                prompts.pinned = true
                prompts.show(.call(CallApp.of(bundleID: "us.zoom.xos")!))
            default:
                prompts.dismiss()
            }
            guard parts.count == 2 else { return log("suggestion \(parts[0])") }
            await capturePanel(titled: MeetingPromptPanel.title, as: parts[1], dir: dir)
        case "modelpicker":
            guard let store = state.store, let screen = state.screen else { return log("no chat shown") }
            let size = NSSize(width: 440, height: 480)
            let host = NSHostingView(rootView: ModelPickerView(chat: screen.chat).frame(width: size.width, height: size.height)
                .environment(store)
                .background(Color(nsColor: .windowBackgroundColor)))
            let offscreen = NSWindow(contentRect: NSRect(origin: .zero, size: size), styleMask: .borderless,
                                     backing: .buffered, defer: false)
            offscreen.contentView = host
            try? await Task.sleep(for: .milliseconds(1500))  // the menu's request
            host.layoutSubtreeIfNeeded()
            guard let rep = host.bitmapImageRepForCachingDisplay(in: host.bounds) else { return log("no bitmap") }
            host.cacheDisplay(in: host.bounds, to: rep)
            let url = dir.appending(path: "\(rest).png")
            try? rep.representation(using: .png, properties: [:])?.write(to: url)
            log("shot \(url.path)")
        case "setmodel":
            let parts = rest.split(separator: "|", omittingEmptySubsequences: false).map { $0.trimmingCharacters(in: .whitespaces) }
            guard parts.count == 3, let chat = state.screen?.chat else { return log("setmodel <model> | <effort> | once|chat") }
            let done = await chat.setModel(parts[0], effort: parts[1], once: parts[2] == "once")
            log("setmodel \(done) \(chat.actionError?.message ?? chat.said ?? "")")
        case "reopen":
            await state.screen?.reopenConfirmed()
            log("reopen: \(state.screen?.chat.actionError?.message ?? "ok") shown=\(String(describing: state.selection))")
        case "titledetails":
            // A popover is a window of its own that `shot` misses: its content drawn in an offscreen window instead.
            guard let store = state.store, let name = state.selection?.instance, let row = store.row(name) else {
                return log("no chat shown")
            }
            let host = NSHostingView(rootView: ChatTitleDetails(instance: name, row: row, archived: state.screen?.archived ?? false) {}
                .environment(store)
                .background(Color(nsColor: .windowBackgroundColor)))
            let offscreen = NSWindow(contentRect: NSRect(origin: .zero, size: host.fittingSize), styleMask: .borderless,
                                     backing: .buffered, defer: false)
            offscreen.contentView = host
            try? await Task.sleep(for: .milliseconds(800))   // the notes' refresh
            host.setFrameSize(host.fittingSize)
            host.layoutSubtreeIfNeeded()
            guard let rep = host.bitmapImageRepForCachingDisplay(in: host.bounds) else { return log("no bitmap") }
            host.cacheDisplay(in: host.bounds, to: rep)
            let url = dir.appending(path: "\(rest).png")
            try? rep.representation(using: .png, properties: [:])?.write(to: url)
            log("shot \(url.path) \(Int(host.bounds.width))x\(Int(host.bounds.height))")
        case "dictation":
            log("dictation: \(FieldDictation.shown.map { String(describing: $0.phase) } ?? "no composer") "
                + "problem=\(FieldDictation.shown?.problem?.message ?? "-") "
                + "draft=\(String(reflecting: state.screen?.chat.draft.text ?? ""))")
        case "dictationwait":
            let parts = rest.split(separator: " ")
            guard parts.count == 2, let seconds = Double(parts[1]) else {
                return log("dictationwait <idle|starting|listening|refining|downloading> <seconds>")
            }
            let wanted = String(parts[0])
            let start = Date()
            func reached() -> Bool {
                FieldDictation.shown.map { String(describing: $0.phase).hasPrefix(wanted) } ?? false
            }
            while !reached(), Date().timeIntervalSince(start) < seconds {
                try? await Task.sleep(for: .milliseconds(50))
            }
            let took = String(format: "%.2f", Date().timeIntervalSince(start))
            log(reached() ? "dictation reached \(wanted) after \(took) s"
                : "dictation did not reach \(wanted) in \(parts[1]) s: \(FieldDictation.shown.map { String(describing: $0.phase) } ?? "no composer")")
        case "voicestate":
            log(voiceState())
        case "voicewait":
            // `<state> <seconds>`: the voice session on screen reaching that state (the panel opens with `menu Talk`).
            let parts = rest.split(separator: " ")
            guard parts.count == 2, let wanted = VoiceState(rawValue: String(parts[0])),
                  let seconds = Double(parts[1]) else {
                return log("voicewait <state> <seconds>; states: \(VoiceState.allCases.map(\.rawValue).joined(separator: ", "))")
            }
            let start = Date()
            while VoiceDebug.current?.state != wanted, Date().timeIntervalSince(start) < seconds {
                try? await Task.sleep(for: .milliseconds(50))
            }
            let took = String(format: "%.2f", Date().timeIntervalSince(start))
            log(VoiceDebug.current?.state == wanted ? "voice reached \(wanted.rawValue) after \(took) s"
                : "voice did not reach \(wanted.rawValue) in \(parts[1]) s; \(voiceState())")
        case "updatemenus":
            // What opening each menu does: its owner brings its items up to date.
            for item in NSApp.mainMenu?.items ?? [] {
                if let menu = item.submenu { menu.delegate?.menuNeedsUpdate?(menu); menu.update() }
            }
        case "layout":
            // The split view's columns, as laid out.
            guard let root = window?.contentView else { return }
            walk(root) { view in
                guard let split = view as? NSSplitView else { return }
                log("split \(split.isVertical ? "columns" : "rows"): " + split.arrangedSubviews
                    .map { "\(Int($0.frame.width))x\(Int($0.frame.height))\($0.isHidden ? " hidden" : "") \($0.effectiveAppearance.name.rawValue)" }
                    .joined(separator: ", "))
                guard let controller = split.delegate as? NSSplitViewController else { return }
                for item in controller.splitViewItems {
                    log("  item \(item.behavior.rawValue) \(type(of: item.viewController)): min \(Int(item.minimumThickness)) max \(item.maximumThickness) hold \(item.holdingPriority.rawValue) collapsed \(item.isCollapsed) sep \(item.titlebarSeparatorStyle.rawValue) view \(Int(item.viewController.view.frame.width)) fit \(Int(item.viewController.view.fittingSize.width))")
                }
            }
            log("window \(Int(window?.frame.width ?? 0))x\(Int(window?.frame.height ?? 0)) content \(Int(window?.contentView?.frame.width ?? 0)) min \(window?.minSize ?? .zero) contentMin \(window?.contentMinSize ?? .zero)")
        case "divider":
            // The divider of the split view that has an inspector, dragged so the inspector is <width> wide.
            guard let width = Double(rest), let root = window?.contentView else { return }
            walk(root) { view in
                guard let split = view as? NSSplitView, let items = (split.delegate as? NSSplitViewController)?.splitViewItems,
                      items.contains(where: { $0.behavior == .inspector }) else { return }
                split.setPosition(split.bounds.width - width - split.dividerThickness, ofDividerAt: 0)
            }
        case "resize":
            // A new window size (`<width> <height>`), as dragging its corner does.
            let size = rest.split(separator: " ").compactMap { Double($0) }
            guard let window, size.count == 2 else { return }
            window.setContentSize(NSSize(width: size[0], height: size[1]))
        case "archived":
            // An earlier chat of the chat shown, as Archived threads opens it.
            guard let name = state.selection?.instance else { return }
            if state.place != .chat { state.place = .chat }   // as the sidebar's earlier chats do
            state.path.append(ArchivedRoute(instance: name, cid: rest))
        case "menus":
            log("menus: " + (NSApp.mainMenu?.items.map(\.title) ?? []).joined(separator: " | "))
        case "tooltips":
            // The toolbar is in the window's frame view, beside the content view.
            for view in descendants(of: window?.contentView?.superview) {
                let label = view.accessibilityLabel() ?? "", tip = view.toolTip ?? "", help = view.accessibilityHelp() ?? ""
                guard !tip.isEmpty || !help.isEmpty || (view is NSControl && !label.isEmpty) else { continue }
                log("control \(String(reflecting: label)) tooltip \(String(reflecting: tip)) help \(String(reflecting: help))")
            }
        case "windows":
            log("windows: " + NSApp.windows.filter(\.isVisible).map { "\($0.title.isEmpty ? "-" : $0.title) \(type(of: $0)) (\(Int($0.frame.width))x\(Int($0.frame.height)))" }.joined(separator: ", "))
            for other in NSApp.windows where other != window {
                log("  \(type(of: other)) visible \(other.isVisible) level \(other.level.rawValue) frame \(other.frame) parent \(other.parent.map { "\(type(of: $0))" } ?? "-") alpha \(other.alphaValue): \(other.contentView.map { describe($0) } ?? "-")")
            }
            log("  children: \(window?.childWindows?.map { "\(type(of: $0))" } ?? [])")
        case "pref":
            // The argument domain, in memory: what `-key value` at launch sets, so the operator's saved preferences
            // (the same bundle identifier as his installed app) are never touched.
            let (key, value) = split(rest)
            var arguments = UserDefaults.standard.volatileDomain(forName: UserDefaults.argumentDomain)
            arguments[key] = value
            UserDefaults.standard.setVolatileDomain(arguments, forName: UserDefaults.argumentDomain)
            NotificationCenter.default.post(name: UserDefaults.didChangeNotification, object: UserDefaults.standard)
            log("pref \(key) = \(UserDefaults.standard.string(forKey: key) ?? "-")")
        case "contacts":
            guard let store = model.session?.store, let openSettings = state.openDevSettings else {
                return log("contacts: no paired Settings window")
            }
            let (page, value) = split(rest)
            let route: ContactSheetRoute?
            switch page {
            case "", "pane": route = nil
            case "invite": route = .invite
            case "paste": route = .paste
            case "accept":
                guard let link = ContactInvitationLink(value) else { return log("contacts: invalid invitation link") }
                route = .accept(link)
            case "detail", "topic", "compare", "share":
                if !value.isEmpty && page != "topic" {
                    route = .contact(value)
                } else {
                    let wanted: ContactState = switch page {
                    case "share": .invited
                    case "compare": .compare
                    default: .active
                    }
                    guard case let .value(answer, _) = try? await store.client.contacts(),
                          let contact = answer.contacts.first(where: { row in
                              if !value.isEmpty { return row.id == value }
                              return row.state == wanted && (page != "topic" || !row.topics.isEmpty)
                          }) else {
                        return log("contacts: no matching contact")
                    }
                    if page == "topic" {
                        guard let topic = contact.topics.first(where: \.hasChangedDocuments) ?? contact.topics.first else {
                            return log("contacts: no topic")
                        }
                        route = .topic(contact.id, topic.id)
                    } else {
                        route = .contact(contact.id)
                    }
                }
            default: return log("contacts: unknown sheet")
            }
            UserDefaults.standard.set(SettingsPane.contacts.rawValue, forKey: SettingsPane.storageKey)
            state.contactsDevRequest.show(route)
            openSettings()
        case "sharewindow":
            let parts = rest.components(separatedBy: " | ")
            guard parts.count == 2 else { return log("sharewindow <instance> | <title>") }
            do {
                let windows = try await SharedWindow.choices(never: [])
                guard let window = windows.first(where: { $0.title.hasPrefix(parts[1]) }) else {
                    return log("no such window among \(windows.count)")
                }
                delegate.screenHost.shared.start(window, with: parts[0])
                log("sharing \(window.app) · \(window.title), server takes it \(delegate.screenHost.shared.isSupported)")
            } catch { log("no windows: \(error)") }
        case "sharestate": log(delegate.screenHost.shared.devState)
        case "sharestop": delegate.screenHost.shared.stop()
        case "maccommands": await macCommands(rest, host: delegate.macCommands)
        case "settingsshot", "instancesettingsshot", "sharesheet":
            // Settings (or an instance's: `instancesettingsshot <instance> <pane> | <name>`) drawn in a window of its
            // own, off every screen: nothing comes in front of the operator's work.
            let parts = rest.components(separatedBy: " | ")
            guard parts.count == 2 else { return log("\(verb) [<instance>] <pane> | <name>") }
            var arguments = UserDefaults.standard.volatileDomain(forName: UserDefaults.argumentDomain)
            let root: AnyView
            if verb == "sharesheet" {
                guard let store = model.session?.store else { return log("no instances store") }
                root = AnyView(ShareWindowSheet(shared: delegate.screenHost.shared, instance: parts[0], client: store.client))
            } else if verb == "instancesettingsshot" {
                let words = parts[0].split(separator: " ").map(String.init)
                guard words.count == 2, let instances = model.session?.store else { return log("no instances store") }
                arguments[InstanceSettingsPane.storageKey] = words[1]
                root = AnyView(InstanceSettingsView(store: instances.settings(words[0]), services: instances.services)
                    .environment(instances)
                    .environment(model))
            } else {
                arguments[SettingsPane.storageKey] = parts[0]
                root = AnyView(MacSettings(model: model, setup: delegate.setup, updates: delegate.updates, state: delegate.state)
                    .environment(delegate.locationSharing)
                    .environment(delegate.screenHost)
                    .environment(delegate.macCommands)
                    .environment(\.coworkSession, delegate.cowork))   // as the Settings scene gives them
            }
            UserDefaults.standard.setVolatileDomain(arguments, forName: UserDefaults.argumentDomain)
            // SHAFT_DEV_SETTINGS_HEIGHT: a taller window, to draw a long pane (Usage) whole.
            let height = Double(ProcessInfo.processInfo.environment["SHAFT_DEV_SETTINGS_HEIGHT"] ?? "") ?? 600
            let offscreen = OffscreenWindow(contentRect: NSRect(x: -30_000, y: -30_000, width: 780, height: height),
                                            styleMask: [.titled, .closable, .resizable, .fullSizeContentView],
                                            backing: .buffered, defer: false)
            offscreen.isReleasedWhenClosed = false
            offscreen.appearance = NSApp.effectiveAppearance
            let hosting = NSHostingView(rootView: root)
            hosting.sceneBridgingOptions = [.toolbars, .title]
            offscreen.contentView = hosting
            offscreen.setFrameOrigin(NSPoint(x: -30_000, y: -30_000))
            offscreen.orderBack(nil)
            if ProcessInfo.processInfo.environment["SHAFT_DEV_UNDER_DESKTOP"] == "1",
               let screen = NSScreen.main {
                // On a screen but under the desktop picture, where nothing shows yet `screencapture -l` draws it with
                // its vibrancy (the sidebar): still nothing in front of the operator.
                offscreen.level = NSWindow.Level(rawValue: Int(CGWindowLevelForKey(.desktopWindow)) - 1)
                offscreen.setFrameOrigin(NSPoint(x: screen.frame.minX + 40, y: screen.frame.minY + 40))
                offscreen.orderBack(nil)
            }
            try? await Task.sleep(for: .seconds(2.5))
            log("settings window at \(offscreen.frame) on a screen \(offscreen.screen != nil) title \(String(reflecting: offscreen.title))")
            // What the window holds, as VoiceOver reads it (the sidebar's panes, the pane's rows).
            func walk(_ element: Any, depth: Int) {
                guard depth < 40, let element = element as? NSAccessibilityProtocol else { return }
                let role = element.accessibilityRole()?.rawValue ?? "-"
                let text = [element.accessibilityLabel(), element.accessibilityTitle(),
                            element.accessibilityValue().map { "\($0)" }].compactMap { $0 }.filter { !$0.isEmpty }
                if !text.isEmpty, ["AXStaticText", "AXButton", "AXRow", "AXCell", "AXPopUpButton", "AXRadioButton",
                                   "AXCheckBox", "AXLink", "AXTextField", "AXSearchField"].contains(role) {
                    log("  ax \(role) \(text.joined(separator: " | "))")
                }
                for child in element.accessibilityChildren() ?? [] { walk(child, depth: depth + 1) }
            }
            walk(offscreen, depth: 0)
            // Vibrancy draws in the window server, which a window off every screen never reaches: draw it in the window.
            for case let effect as NSVisualEffectView in descendants(of: offscreen.contentView?.superview) {
                effect.blendingMode = .withinWindow
            }
            try? await Task.sleep(for: .milliseconds(300))
            // As `capture`: the terminal running this answers with `screencapture -l`, vibrancy included.
            let ack = dir.appending(path: "\(parts[1])-screen.ack")
            try? FileManager.default.removeItem(at: ack)
            log("CAPTURE \(parts[1])-screen \(offscreen.windowNumber)")
            let start = Date()
            while !FileManager.default.fileExists(atPath: ack.path), Date().timeIntervalSince(start) < 5 {
                try? await Task.sleep(for: .milliseconds(50))
            }
            if let view = offscreen.contentView?.superview ?? offscreen.contentView,
               let rep = view.bitmapImageRepForCachingDisplay(in: view.bounds) {
                view.cacheDisplay(in: view.bounds, to: rep)
                let url = dir.appending(path: "\(parts[1]).png")
                try? rep.representation(using: .png, properties: [:])?.write(to: url)
                log("shot \(url.path)")
            }
            offscreen.orderOut(nil)
            offscreen.close()
        case "eventcard":
            // An event's popover in the Calendar, off every screen: `shot` misses a popover, a window of its own.
            let parts = rest.components(separatedBy: " | ")
            guard parts.count == 2, let instances = state.store, let name = state.selection?.instance else {
                return log("eventcard <event id> | <name>, with a chat shown")
            }
            let calendar = CalendarStore(client: instances.client, instance: name)
            await calendar.refresh(AgendaWindow.agenda(from: .now))
            guard let event = calendar.listing?.events.first(where: { $0.eventId == parts[0] }) else {
                return log("no event \(parts[0])")
            }
            let actions = CalendarActions(store: calendar, instances: instances, openThread: { _ in }, openMeeting: { _ in },
                                          joinAndRecord: { _ in }, recording: false, review: { _ in })
            let card = NSHostingView(rootView: WeekEntryPopover(entry: .event(event), actions: actions) {}
                .environment(instances)
                .background(Color(nsColor: .windowBackgroundColor)))
            let offscreen = NSWindow(contentRect: NSRect(origin: .zero, size: card.fittingSize), styleMask: .borderless,
                                     backing: .buffered, defer: false)
            offscreen.appearance = NSApp.effectiveAppearance
            offscreen.contentView = card
            try? await Task.sleep(for: .milliseconds(800))
            offscreen.setContentSize(card.fittingSize)
            card.layoutSubtreeIfNeeded()
            try? await Task.sleep(for: .milliseconds(300))
            guard let rep = card.bitmapImageRepForCachingDisplay(in: card.bounds) else { return log("no bitmap") }
            card.cacheDisplay(in: card.bounds, to: rep)
            let url = dir.appending(path: "\(parts[1]).png")
            try? rep.representation(using: .png, properties: [:])?.write(to: url)
            log("shot \(url.path) \(Int(card.bounds.width))x\(Int(card.bounds.height))")
        case "shotwindow":
            // The visible window with that title (Settings), drawn as `shot` draws the main one.
            guard let other = NSApp.windows.first(where: { $0.isVisible && $0.title == rest }),
                  let view = other.contentView?.superview ?? other.contentView,
                  let rep = view.bitmapImageRepForCachingDisplay(in: view.bounds) else { return log("no window \(rest)") }
            view.cacheDisplay(in: view.bounds, to: rep)
            let url = dir.appending(path: "window-\(rest).png")
            try? rep.representation(using: .png, properties: [:])?.write(to: url)
            log("shot \(url.path)")
        case "closeask":
            // The window's red button, or ⌘W with the chat in front.
            window?.performClose(nil)
            log("closeask: visible \(window?.isVisible ?? false)")
        case "quitask":
            // A quit while a tab holds something: the app stays and asks. `quit` ends the run whatever is open.
            guard state.tabs.holds else { return log("quitask: no tab holds anything") }
            // From the run loop, as a menu's: asked from a task, a quit that is put off waits for that very task.
            RunLoop.main.perform { MainActor.assumeIsolated { NSApp.terminate(nil) } }
            try? await Task.sleep(for: .seconds(1))
            log("quitask: still running")
        case "tab":
            tab(rest, state: state)
        case "tabs":
            logTabs(state)
        case "sidepins":
            // What the sidebar draws as pinned: the pages pinned to it, and each instance's pinned threads.
            let threads = (state.store?.instances ?? []).flatMap { instance in
                (state.store?.threads(instance.name)?.threads ?? []).filter(\.isPinned).map { "\(instance.name)/\($0.title)" }
            }
            log("sidepins: \((state.store?.pins ?? []).map(\.id)) threads \(threads)")
        case "tabdrag":
            // A tab dragged by the mouse: `tabdrag <n> <x> <y>`, the nth tab (from 1, the chat's aside) let go at that
            // point of the window, from its top left corner.
            let parts = rest.split(separator: " ").compactMap { Double($0) }
            guard parts.count == 3, let window, let from = tabCentre(Int(parts[0]), state: state) else { return log("tabdrag <n> <x> <y>") }
            let height = window.contentView?.superview?.bounds.height ?? window.frame.height
            // Straight to the window: one behind others takes no posted click.
            let (start, end) = (NSPoint(x: from.x, y: height - from.y), NSPoint(x: parts[1], y: height - parts[2]))
            takeFirstMouse(at: start, in: window)
            send(.leftMouseDown, at: start, in: window)
            for step in 1...10 {
                let t = CGFloat(step) / 10
                send(.leftMouseDragged, at: NSPoint(x: start.x + (end.x - start.x) * t, y: start.y + (end.y - start.y) * t),
                     in: window)
                try? await Task.sleep(for: .milliseconds(30))
            }
            log("tabdrag over \(state.tabs.drag.map { "\($0.drop)" } ?? "nothing")")
            send(.leftMouseUp, at: end, in: window)
        case "siderow", "cmdsiderow":
            // The nth row of the sidebar (from 0) chosen, as a click or a Command-click chooses it: its table takes no
            // scripted click in a window behind others, so the row is selected in the table itself.
            guard let table = descendants(of: window?.contentView).compactMap({ $0 as? NSTableView })
                    .min(by: { $0.convert($0.bounds, to: nil).minX < $1.convert($1.bounds, to: nil).minX }),
                  let row = Int(rest), row < table.numberOfRows else { return log("no sidebar row \(rest)") }
            let before = table.selectedRow
            LinkWindows.scripted = verb == "cmdsiderow" ? .background : .tab
            table.selectRowIndexes([row], byExtendingSelection: false)
            try? await Task.sleep(for: .milliseconds(600))
            LinkWindows.scripted = nil
            log("\(verb) \(row) of \(table.numberOfRows): table row \(before) -> \(table.selectedRow)")
            logTabs(state)
        case "rowdrag":
            // `rowdrag <a> <b> [0…1]`: row a of the sidebar (from 0) dropped on row b, that far down it (0.5). What the
            // row puts on the pasteboard and what takes it are AppKit's own; only the pointer is made up.
            let parts = rest.split(separator: " ").compactMap { Double($0) }
            guard parts.count >= 2, let window, let table = descendants(of: window.contentView).compactMap({ $0 as? NSTableView })
                    .min(by: { $0.convert($0.bounds, to: nil).minX < $1.convert($1.bounds, to: nil).minX }) else {
                return log("rowdrag <a> <b> [0…1]")
            }
            let (from, to) = (Int(parts[0]), Int(parts[1]))
            let outline = table as? NSOutlineView       // what a sidebar list is
            guard let writer = outline.map({ outline in
                outline.item(atRow: from).flatMap { outline.dataSource?.outlineView?(outline, pasteboardWriterForItem: $0) }
            }) ?? table.dataSource?.tableView?(table, pasteboardWriterForRow: from) else {
                return log("rowdrag: row \(from) of \(type(of: table)) is not dragged")
            }
            let board = NSPasteboard(name: .init("dev.shaft.rowdrag"))
            board.clearContents()
            board.writeObjects([writer])
            let rect = table.rect(ofRow: to)
            let point = table.convert(NSPoint(x: rect.midX, y: rect.minY + rect.height * (parts.count > 2 ? parts[2] : 0.5)), to: nil)
            let drag = ScriptedDrag(window: window, point: point, board: board, source: table)
            var target = window.contentView?.superview?.hitTest(point)
            var op: NSDragOperation = []
            while let view = target {
                if !view.registeredDraggedTypes.isEmpty {
                    op = view.draggingEntered(drag)
                    op = view.draggingUpdated(drag)
                    log("rowdrag: \(type(of: view)) takes \(board.types?.map(\.rawValue) ?? []) as \(op.rawValue)")
                    if op != [] { break }
                    view.draggingExited(drag)
                }
                target = view.superview
            }
            guard let target, op != [] else { return log("rowdrag: nothing takes it") }
            log("rowdrag: dropped \(target.prepareForDragOperation(drag) && target.performDragOperation(drag))")
            target.concludeDragOperation(drag)
        case "tabmiddle":
            // The wheel pressed over the nth tab (from 1), through the app's own event queue, so the monitor that takes
            // it in real use takes it here: handed straight to its method, a click that never got there passed
            // (2026-12-18).
            guard let n = Int(rest), n > 0, let window, let point = tabCentre(n, state: state) else {
                return log("tabmiddle <n>")
            }
            let height = window.contentView?.superview?.bounds.height ?? window.frame.height
            for type in [NSEvent.EventType.otherMouseDown, .otherMouseUp] {
                guard let event = NSEvent.mouseEvent(with: type, location: NSPoint(x: point.x, y: height - point.y),
                                                     modifierFlags: [], timestamp: ProcessInfo.processInfo.systemUptime,
                                                     windowNumber: window.windowNumber, context: nil, eventNumber: 0,
                                                     clickCount: 1, pressure: 1), let cg = event.cgEvent else {
                    return log("tabmiddle: no event")
                }
                cg.setIntegerValueField(.mouseEventButtonNumber, value: 2)
                guard let wheel = NSEvent(cgEvent: cg) else { return log("tabmiddle: no event") }
                log("tabmiddle: \(type == .otherMouseDown ? "down" : "up") button \(wheel.buttonNumber) window "
                    + "\(wheel.windowNumber) (\(window.windowNumber)) at \(wheel.locationInWindow)")
                NSApp.postEvent(wheel, atStart: false)
            }
            try? await Task.sleep(for: .milliseconds(500))
            logTabs(state)
        case "docs":
            // The documents toggled with no animation (a locked screen runs none).
            var transaction = Transaction()
            transaction.disablesAnimations = true
            withTransaction(transaction) { state.screen?.showDocuments.toggle() }
        case "docwindow":
            // A document in a window of its own (the inspector's Open in New Window), from the open chat.
            guard let screen = state.screen else { return log("no chat") }
            let ref = DocumentWindowRef(instance: screen.instance, path: rest, cid: nil, archived: false)
            DocumentWindowOrigins.shared.note(ref)
            state.openWindow?(id: DocumentWindowRef.windowID, value: ref)
        case "doc":
            // A document opened in the documents, as a chip or a document card in the feed opens it.
            state.screen?.openDocument(rest)
        case "panel":
            let kinds: [String: SidePanelKind] = ["documents": .documents, "artifacts": .artifacts, "cycles": .cycles]
            guard let kind = kinds[rest] else { return log("no panel \(rest)") }
            var transaction = Transaction()
            transaction.disablesAnimations = true
            withTransaction(transaction) {
                state.screen?.sidePanel = kind
                state.screen?.showDocuments = true
            }
        case "artifact":
            var transaction = Transaction()
            transaction.disablesAnimations = true
            withTransaction(transaction) { state.screen?.openArtifact(rest) }
        case "artifactdelete":
            guard let delete = state.screen?.devDeleteArtifact else { return log("no Artifacts panel") }
            let deleted = await delete(rest)
            log("artifactdelete \(rest): \(deleted)")
        case "contextpick", "fork":
            // Fork through the same message menu action as a context pick.
            let parts = verb == "fork" ? [rest, String(localized: "New Thread From Here")]
                : rest.components(separatedBy: " | ")
            guard parts.count == 2, let (view, range) = find(parts[0]) else { return log("no message shows \"\(rest)\"") }
            guard let menu = contextMenuOf(view, range),
                  let item = menu.items.first(where: { $0.title == parts[1] }), let action = item.action else {
                return log("no item \"\(parts[1])\"")
            }
            NSApp.sendAction(action, to: item.target, from: item)
        case "retryunsent":
            // What a not-sent message's Retry does: the same message, with its mid, sent again.
            guard let chat = state.screen?.chat, let entry = chat.unsent.first else { return log("nothing not sent") }
            _ = await chat.retry(entry.mid)
        case "quicklook":
            // A file opened as a file chip opens it: the file preview sheet over the window.
            state.screen?.preview.open(local: URL(fileURLWithPath: rest))
            try? await Task.sleep(for: .seconds(2))
            log("file preview sheet requested: \(state.screen?.preview.showing == true), markdown page: \(state.screen?.preview.page != nil)")
        case "threads":
            // The shown instance's threads as the sidebar lists them: "*" pinned, "~" movable by hand.
            guard let name = state.selection?.instance, let list = state.store?.threads(name) else { return log("threads: none") }
            log("threads: " + list.threads.map { "\($0.title)\($0.isPinned ? "*" : "")\($0.movable == true ? "~" : "")" }
                .joined(separator: ", ") + " order \(list.order ?? "-")")
        case "sections":
            // The shown instance's threads by section, as the sidebar draws them: a folded section in brackets.
            guard let store = state.store else { return log("sections: none") }
            let cowork = SidebarCowork.today()
            var top = SidebarCowork.rows(in: store, today: cowork).map { tag, thread in
                "\(tag.instance): \(thread.title)" + (thread.unread ? "!" : "")
            }
            if let name = SidebarCowork.starter(in: store, today: cowork) {
                top.append("\(name) (not started)")
            }
            var sections = top.isEmpty ? [] : ["Co-work: " + top.joined(separator: ", ")]
            if let name = state.shownSelection?.instance, let list = store.threads(name) {
                let groups = ThreadGroups.shown(list, cowork: cowork)
                sections += groups.sections.map { section in
                    let title = "\(section.group.title)(\(section.unreadCount))"
                    let folded = groups.showsHeaders && ThreadGroupFolding.folded(name, section.group)
                    return (folded ? "[\(title)]" : title) + ": "
                        + section.threads.map { $0.title + ($0.unread ? "!" : "") }.joined(separator: ", ")
                }
            } else if top.isEmpty {
                return log("sections: none")
            }
            log("sections: " + sections.joined(separator: " | "))
        case "group":
            await group(rest, state: state)
        case "rows":
            // The chat list as drawn: name, unread, replying.
            log("rows: " + (state.store?.instances.map { "\($0.name)\($0.unread ? " (unread)" : "")\($0.replying ? " (replying)" : "")" } ?? []).joined(separator: ", ") + " badge \(state.store?.badge ?? -1)")
        case "cardfold":
            state.screen?.foldPinnedCard()
        case "cardundo":
            guard let screen = state.screen, let id = screen.justClosedCard else { return log("cardundo: no close to undo") }
            await screen.reopenPinnedCard(id)
        case "cardstate":
            guard let screen = state.screen else { return log("cardstate: no chat") }
            let shown = screen.cardsShown
            let active = screen.chat.activeCards
            log("cards=\(active.map(\.id)) open=\(shown.openID ?? "-") updated=\(active.filter(shown.hasUpdate).map(\.id)) closed=\(screen.chat.closedCards.map(\.id)) undo=\(screen.justClosedCard ?? "-") quotes=\(screen.chat.draft.quotes.compactMap(\.card))")
        case "cardopen", "cardclose", "cardartifact", "cardquote", "cardselect":
            guard let screen = state.screen, let card = screen.chat.activeCards.first(where: { $0.id == rest })
            else { return log("\(verb): no active card \(rest)") }
            switch verb {
            case "cardopen": screen.openPinnedCard(card)
            case "cardclose": await screen.closePinnedCard(card)
            case "cardartifact": await screen.makePinnedCardArtifact(card)
            case "cardquote": screen.replyToPinnedCard(card)
            default: screen.selectPinnedCard(card)
            }
        case "selecttext":
            // `<doc> | <text>`: Select text over that text (as a message's or a document's Select text opens it).
            let parts = rest.components(separatedBy: " | ")
            guard parts.count == 2 else { return log("selecttext <doc> | <text>") }
            state.screen?.select(parts[1], doc: parts[0])
        case "sheetpick":
            // `<text> | <item>`: in the sheet's text, select <text> and pick that item of its right-click menu.
            let parts = rest.components(separatedBy: " | ")
            guard parts.count == 2, let sheet = window?.attachedSheet,
                  let view = textView(in: sheet.contentView) else { return log("no sheet with text") }
            let range = (view.string as NSString).range(of: parts[0])
            guard range.location != NSNotFound else { return log("the sheet does not show \"\(parts[0])\"") }
            view.window?.makeFirstResponder(view)
            view.setSelectedRange(range)
            guard let menu = contextMenuOf(view, range) else { return log("no menu") }
            log("sheet menu: " + menu.items.map { $0.isSeparatorItem ? "|" : $0.title }.joined(separator: " · "))
            guard let item = menu.items.first(where: { $0.title == parts[1] }), let action = item.action else {
                return log("no item \"\(parts[1])\"")
            }
            NSApp.sendAction(action, to: item.target, from: item)
        case "toolbarmenu":
            // SwiftUI's toolbar Menu: an item whose overflow form holds the menu's items.
            func submenus(of menu: NSMenu) -> [NSMenu] {
                menu.delegate?.menuNeedsUpdate?(menu)      // SwiftUI fills a submenu (Download) as it opens
                return [menu] + menu.items.compactMap(\.submenu).flatMap(submenus)
            }
            let menus = (window?.toolbar?.items ?? []).compactMap { $0.menuFormRepresentation?.submenu }.flatMap(submenus)
            guard let (menu, index) = menus.lazy.compactMap({ menu in
                menu.items.firstIndex(where: { $0.title == rest }).map { (menu, $0) }
            }).first else {
                return log("no toolbar menu item \"\(rest)\" in " + menus.map { $0.items.map(\.title).joined(separator: " · ") }.joined(separator: " | "))
            }
            menu.performActionForItem(at: index)
        case "sheetstate":
            // What the sheet's text has selected, and whether it still has the keyboard.
            guard let sheet = window?.attachedSheet, let view = textView(in: sheet.contentView) else {
                return log("no sheet with text")
            }
            let got = view.selectedRange()
            log("sheet selection \(got) \(String(reflecting: (view.string as NSString).substring(with: got))) first=\(sheet.firstResponder.map { String(describing: type(of: $0)) } ?? "-") key=\(sheet.isKeyWindow)")
        case "sheetdrag":
            // A person's drag over <text> in the sheet's text (mouse events to the sheet's window).
            guard let sheet = window?.attachedSheet, let view = textView(in: sheet.contentView) else {
                return log("no sheet with text")
            }
            let range = (view.string as NSString).range(of: rest)
            guard range.location != NSNotFound else { return log("the sheet does not show \"\(rest)\"") }
            let (start, end) = (point(view, range.location), point(view, NSMaxRange(range) - 1, end: true))
            mouse(.leftMouseDown, at: start, in: sheet)
            for step in 1...4 {
                let t = CGFloat(step) / 4
                mouse(.leftMouseDragged, at: NSPoint(x: start.x + (end.x - start.x) * t, y: start.y + (end.y - start.y) * t),
                      in: sheet)
            }
            mouse(.leftMouseUp, at: end, in: sheet)
            try? await Task.sleep(for: .milliseconds(300))
            let got = view.selectedRange()
            log("sheet selection \(got) \(String(reflecting: (view.string as NSString).substring(with: got))) first=\(sheet.firstResponder.map { String(describing: type(of: $0)) } ?? "-") selectable=\(view.isSelectable)")
        case "hover":
            // The pointer moved over <text> in a message (the window must take mouse moves: in front).
            guard let (view, range) = find(rest) else { return log("no message shows \"\(rest)\"") }
            let at = point(view, range.location)
            for dx in stride(from: -40.0, through: 0, by: 10) { mouse(.mouseMoved, at: NSPoint(x: at.x + dx, y: at.y)) }
        case "until":
            // Wait (up to 20 s) until the chat shown has its feed, then log how long that took.
            let start = Date()
            while state.screen?.chat.feed == nil, Date().timeIntervalSince(start) < 20 {
                try? await Task.sleep(for: .milliseconds(20))
            }
            log("feed after \(Int(Date().timeIntervalSince(start) * 1000)) ms: \(state.screen?.chat.content?.items.count ?? -1) items, \(state.screen?.chat.content?.earlier ?? -1) earlier")
        case "selection":
            // What is selected in the message that has the keyboard.
            let view = window?.firstResponder as? MessageNSTextView
            log("selection: \(view.map { String(reflecting: $0.selectedText ?? "") } ?? "no message has the keyboard")")
        case "cleardraft":
            state.screen?.chat.draft = Draft()
        case "dropfile", "dropimage":
            let words = rest.split(separator: " ", maxSplits: 2).map(String.init)
            guard words.count == 3, let x = Double(words[0]), let y = Double(words[1]), let window else {
                return log("\(verb) needs <x> <y> <path>")
            }
            await MacDevDrop.drop(URL(fileURLWithPath: words[2]), asImage: verb == "dropimage", at: NSPoint(x: x, y: y), in: window, log: log)
        case "pastefile":
            // A file copied in Finder, pasted into the composer (a private pasteboard: the operator's stays as it is).
            let board = NSPasteboard(name: .init("io.github.dgrassi1984.shaft.dev"))
            board.clearContents()
            board.writeObjects([URL(fileURLWithPath: rest) as NSURL])
            guard let window, let field = firstComposer(in: window.contentView) else { return log("no composer") }
            log("pasted files: \(field.pasteFiles(from: board))")
        case "close":
            window?.performClose(nil)
        case "nofocus":
            window?.makeFirstResponder(nil)
        case "capture":
            // The window as the screen shows it, vibrancy and glass included: a `screencapture -l` from the terminal
            // that runs this, which watches for this line and answers with `<name>.ack` (the app has no such right).
            let ack = dir.appending(path: "\(rest).ack")
            try? FileManager.default.removeItem(at: ack)
            // Where the pointer is (a hover over the toolbar changes what it draws), and whether the window has the keys.
            if keepFront { await comeToFront() }
            let pointer = NSEvent.mouseLocation
            log("window [key \(window?.isKeyWindow ?? false) occluded \(!(window?.occlusionState.contains(.visible) ?? false)) active \(NSApp.isActive)] pointer \(Int(pointer.x)),\(Int(pointer.y)) in window \(window?.frame.contains(pointer) ?? false)")
            log("CAPTURE \(rest) \(window?.windowNumber ?? 0)")
            let start = Date()
            while !FileManager.default.fileExists(atPath: ack.path), Date().timeIntervalSince(start) < 5 {
                try? await Task.sleep(for: .milliseconds(50))
            }
        case "capturewindow":
            // `<title> | <name>`: as `capture`, for the visible window with that title (Settings).
            let parts = rest.components(separatedBy: " | ")
            guard parts.count == 2, let other = NSApp.windows.first(where: { $0.isVisible && $0.title == parts[0] }) else {
                return log("no window \(rest)")
            }
            let ack = dir.appending(path: "\(parts[1]).ack")
            try? FileManager.default.removeItem(at: ack)
            log("CAPTURE \(parts[1]) \(other.windowNumber)")
            let start = Date()
            while !FileManager.default.fileExists(atPath: ack.path), Date().timeIntervalSince(start) < 5 {
                try? await Task.sleep(for: .milliseconds(50))
            }
        case "cowork":
            let cowork = delegate.cowork
            switch rest {
            case "on": cowork.setDevEnabled(true)
            case "off": cowork.setDevEnabled(false)
            case "state": break
            case "hold on": cowork.hold(true)
            case "hold off": cowork.hold(false)
            case "tap":
                cowork.hold(true)
                cowork.hold(false)
            case "esc": log("cowork esc: \(delegate.devCancelCoworkTalk())")
            default: return log("cowork: expected on, off, state, hold on, hold off, tap or esc")
            }
            log("cowork: \(cowork.debugStatus) mode=\(cowork.mode.rawValue) cues=\(delegate.coworkSystem?.cues.map { "\($0)" }.joined(separator: ",") ?? "-") refusals=\(delegate.coworkSystem?.refusals ?? []) spoken=\(delegate.coworkSystem?.spoken.count ?? 0) live=\(delegate.coworkSystem?.sentences ?? []) audio=\(String(describing: IOSAudioUse.shared.owner)) reading=\(IOSAudioUse.shared.isReadingAloud)")
            for request in cowork.queue.active + cowork.queue.finished {
                let state = switch request.state {
                case .sending: "sending"
                case .queued: "queued"
                case .working: "working"
                case .done(let route, _): "done(\(route.rawValue))"
                case .failed: "failed"
                }
                let count = request.text.split(whereSeparator: \.isWhitespace).count
                log("cowork queue \(request.id): \(state) \(count) words")
            }
        case "appearance":
            NSApp.appearance = NSAppearance(named: rest == "dark" ? .darkAqua : .aqua)
        case "blocks":
            guard let root = window?.contentView else { return }
            var index = 0
            walk(root) { view in
                guard let block = view as? MessageBlockView else { return }
                log("block \(index): \(block.driveDescription)")
                index += 1
            }
        case "scrollblock":
            let parts = rest.split(separator: " ").compactMap { Double($0) }
            guard parts.count == 2, let root = window?.contentView else { return log("scrollblock <n> <x>") }
            var blocks: [MessageBlockView] = []
            walk(root) { view in if let block = view as? MessageBlockView { blocks.append(block) } }
            guard Int(parts[0]) < blocks.count else { return log("no block \(rest)") }
            blocks[Int(parts[0])].scrollSideways(to: parts[1])
        case "wheelblock":
            let parts = rest.split(separator: " ").compactMap { Int32($0) }
            guard parts.count == 3, let root = window?.contentView else { return log("wheelblock <n> <dx> <dy>") }
            var blocks: [MessageBlockView] = []
            walk(root) { view in if let block = view as? MessageBlockView { blocks.append(block) } }
            guard Int(parts[0]) < blocks.count else { return log("no block \(rest)") }
            let block = blocks[Int(parts[0])]
            func feedY() -> CGFloat { block.enclosingScrollView?.enclosingScrollView?.contentView.bounds.minY
                ?? sequence(first: block.superview) { $0?.superview }.compactMap { $0 as? NSScrollView }.first?.contentView.bounds.minY ?? -1 }
            let before = (block.driveDescription, feedY())
            for phase in [CGScrollPhase?.none, .none] {
                guard let cg = CGEvent(scrollWheelEvent2Source: nil, units: .pixel, wheelCount: 2, wheel1: parts[2],
                                       wheel2: parts[1], wheel3: 0) else { continue }
                if let phase { cg.setIntegerValueField(.scrollWheelEventScrollPhase, value: Int64(phase.rawValue)) }
                guard let event = NSEvent(cgEvent: cg) else { continue }
                block.driveText?.scrollWheel(with: event)
                log("wheel: passes to the feed: \(block.drivePassing)")
            }
            try? await Task.sleep(for: .milliseconds(300))
            log("wheel: block \(before.0) -> \(block.driveDescription); feed \(Int(before.1)) -> \(Int(feedY()))")
        case "earlier":
            // What "Show the N earlier messages" does (a SwiftUI button in the feed, which a script cannot press).
            state.screen?.chat.showEarlier()
        case "scrollfeed":
            // Wheel events of <dy> points each, <n> of them a frame apart, straight to the feed's scroll view (the
            // tallest one in the window); logs how long they took and where the feed went.
            let parts = rest.split(separator: " ").compactMap { Int32($0) }
            guard parts.count == 2, parts[1] > 0, let root = window?.contentView else { return log("scrollfeed <dy> <n>") }
            guard let feed = feedScrollView(in: root) else { return log("no scroll view") }
            let before = feed.contentView.bounds.minY
            let start = ContinuousClock.now
            for _ in 0..<parts[1] {
                guard let cg = CGEvent(scrollWheelEvent2Source: nil, units: .pixel, wheelCount: 1, wheel1: parts[0],
                                       wheel2: 0, wheel3: 0), let event = NSEvent(cgEvent: cg) else { continue }
                feed.scrollWheel(with: event)
                try? await Task.sleep(for: .milliseconds(16))
            }
            let (seconds, attoseconds) = (ContinuousClock.now - start).components
            log("scrollfeed: \(parts[1]) events in \(seconds * 1000 + attoseconds / 1_000_000_000_000_000) ms, "
                + "feed \(Int(before)) -> \(Int(feed.contentView.bounds.minY)) of \(Int(feed.documentView?.frame.height ?? 0))")
        case "swipefeed":
            // A trackpad swipe, unlike `scrollfeed`'s wheel: <n> finger events of <dy> points each, then momentum that
            // dies away, with the phases a real one carries (SwiftUI's scroll phases and AppKit's live scroll follow them).
            let parts = rest.split(separator: " ").compactMap { Int($0) }
            guard parts.count == 2, parts[1] > 0, let feed = feedScrollView() else { return log("swipefeed <dy> <n>") }
            let before = feed.contentView.bounds.minY
            func send(_ dy: Int, phase: Int64, momentum: Int64) async {
                guard let cg = CGEvent(scrollWheelEvent2Source: nil, units: .pixel, wheelCount: 1, wheel1: Int32(dy),
                                       wheel2: 0, wheel3: 0) else { return }
                cg.setIntegerValueField(.scrollWheelEventIsContinuous, value: 1)
                cg.setIntegerValueField(.scrollWheelEventScrollPhase, value: phase)
                cg.setIntegerValueField(.scrollWheelEventMomentumPhase, value: momentum)
                if let event = NSEvent(cgEvent: cg) { feed.scrollWheel(with: event) }
                try? await Task.sleep(for: .milliseconds(16))
            }
            await send(0, phase: 1, momentum: 0)                                      // began
            for _ in 0..<parts[1] { await send(parts[0], phase: 2, momentum: 0) }     // changed
            await send(0, phase: 4, momentum: 0)                                      // ended
            var speed = Double(parts[0])
            await send(Int(speed), phase: 0, momentum: 1)
            while abs(speed) >= 1 { speed *= 0.9; await send(Int(speed), phase: 0, momentum: 2) }
            await send(0, phase: 0, momentum: 3)
            log("swipefeed: feed \(Int(before)) -> \(Int(feed.contentView.bounds.minY)) of \(Int(feed.documentView?.frame.height ?? 0))")
        case "feedgeom":
            guard let feed = feedScrollView() else { return log("no scroll view") }
            let clip = feed.contentView
            let drawn = inkedRows(clip)
            let height = feed.documentView?.frame.height ?? 0
            log("feedgeom: y \(Int(clip.bounds.minY)) visible \(Int(clip.bounds.height)) of \(Int(height)), "
                + "end \(Int(height - clip.bounds.maxY)) pt below, drawn rows \(drawn) of \(Int(clip.bounds.height)) pt -> "
                + (drawn == 0 ? "BLANK" : "shown") + ", pill \(LatestPillButton.drawn ? "shown" : "none")")
        case "feedwatch":
            guard let seconds = Double(rest), seconds.isFinite, seconds > 0 else { return log("feedwatch <seconds>") }
            let start = ProcessInfo.processInfo.systemUptime
            let startMoves = FeedView.moves
            var previous: (y: CGFloat, height: CGFloat)?
            var samples = 0, yChanges = 0, heightChanges = 0, reversals = 0, direction = 0
            var minHeight = CGFloat.infinity, maxHeight: CGFloat = 0
            var lastChange: TimeInterval?
            while true {
                guard let feed = feedScrollView() else { return log("feedwatch: no scroll view") }
                let clip = feed.contentView
                let y = clip.bounds.minY, height = feed.documentView?.frame.height ?? 0
                let elapsed = ProcessInfo.processInfo.systemUptime - start
                samples += 1
                minHeight = min(minHeight, height)
                maxHeight = max(maxHeight, height)
                if let previous {
                    let dy = y - previous.y
                    if abs(dy) > 0.5 {
                        yChanges += 1
                        let nextDirection = dy > 0 ? 1 : -1
                        if direction != 0, direction != nextDirection { reversals += 1 }
                        direction = nextDirection
                        lastChange = elapsed
                    }
                    if abs(height - previous.height) > 0.5 {
                        heightChanges += 1
                        lastChange = elapsed
                    }
                }
                previous = (y, height)
                if elapsed >= seconds {
                    let last = lastChange.map { "at \(Int($0 * 1000)) ms" } ?? "none"
                    let moving = lastChange.map { elapsed - $0 <= 1 } ?? false
                    let range = String(format: "%.1f/%.1f", minHeight, maxHeight)
                    let end = String(format: "%.1f", height - clip.bounds.maxY)
                    let drawn = inkedRows(clip)
                    log("feedwatch: samples \(samples), y changes \(yChanges), height changes \(heightChanges), "
                        + "reversals \(reversals), min/max height \(range), "
                        + "last change \(last) of \(Int(elapsed * 1000)) ms, end \(end) pt below, "
                        + (drawn == 0 ? "BLANK" : "shown") + " -> " + (moving ? "MOVING" : "rest")
                        + ", moves \(FeedView.moves - startMoves)")
                    break
                }
                try? await Task.sleep(for: .milliseconds(16))
            }
        case "feedblank":
            guard let count = Int(rest), count > 0 else { return log("feedblank <n>") }
            FeedView.pretendBlank = count
            state.screen?.jumpToLatest += 1
        case "feedmute":
            guard ["on", "off"].contains(rest) else { return log("feedmute <on|off>") }
            FeedView.muteMarker = rest == "on"
        case "latest":
            state.screen?.jumpToLatest += 1
        case "quit":
            log("done")
            for tab in state.tabs.model.tabs { state.tabs.pageGuard(tab.id).holds = { false } }
            for window in NSApp.windows { window.attachedSheet?.preventsApplicationTerminationWhenModal = false }
            RunLoop.main.perform { MainActor.assumeIsolated { NSApp.terminate(nil) } }
        case "place":
            // What the sidebar's Meetings or Reminders row, or a chat's, shows in the detail pane (the rows are SwiftUI
            // buttons a script cannot press).
            switch rest {
            case "meetings": state.show(.meetings)
            case "reminders": state.show(.reminders)
            case "approvals": state.show(.approvals)
            case "work", "waiting", "commitments": state.reveal(.work)  // as the row does, without bringing the window forward
            case "unread": state.reveal(.unread)
            case "artifacts": state.reveal(.artifacts)
            case "archive": state.reveal(.archive)
            case "contacts": state.reveal(.contacts)
            case let page where page.hasPrefix("pin:"):
                // A pinned row's click: `pin:<n>`, the sidebar's nth pin (from 0), over the pane.
                if let n = Int(page.dropFirst(4)), let pins = state.store?.pins, pins.indices.contains(n) {
                    state.openPage(pins[n])
                }
            default: if let chat = state.selection { state.open(chat) }
            }
            log("place \(state.place), contact open \(state.contactOpen ?? "none")")
        case "contact":
            // A click on a contact's row in Contacts (a SwiftUI button): its conversation pushed over the list.
            state.place = .contacts
            state.contactOpen = rest
            log("contact open \(rest)")
        case "work":
            state.reveal(.work)
            log("work open")
        case "workdetail":
            state.reveal(.work)
            let parts = rest.split(separator: " ", maxSplits: 1).map(String.init)
            if parts.isEmpty {
                state.workDevRequest.show(.index(1))
            } else if parts[0] == "routines" {
                state.workDevRequest.show(.routines)
            } else if parts[0] == "upkeep" {
                state.workDevRequest.show(.upkeep)
            } else if parts == ["cycle"] {
                state.workDevRequest.show(.cycle)
            } else if parts.count == 1, let index = Int(parts[0]), index > 0 {
                state.workDevRequest.show(.index(index))
            } else if parts.count == 2 {
                state.workDevRequest.show(.id(instance: parts[0], id: parts[1]))
            } else {
                state.workDevRequest.show(.id(instance: nil, id: parts[0]))
            }
            log("workdetail \(rest.isEmpty ? "1" : rest)")
        case "tables":
            // Each list in the window: its rows and their heights, left to right.
            for table in descendants(of: window?.contentView).compactMap({ $0 as? NSTableView }) {
                let heights = (0..<table.numberOfRows).map { Int(table.rect(ofRow: $0).height) }
                log("list at x \(Int(table.convert(table.bounds, to: nil).minX)): rows \(table.numberOfRows) heights \(heights)")
            }
        case "tablerow":
            // `<n> [cmd|shift]`: a click on row n of the rightmost list in the window (Meetings' beside the sidebar's).
            let parts = rest.split(separator: " ").map(String.init)
            guard let row = parts.first.flatMap(Int.init) else { return log("tablerow <n> [cmd|shift]") }
            let tables = descendants(of: window?.contentView).compactMap { $0 as? NSTableView }
                .filter { $0.window != nil && $0.numberOfRows > 0 }
                .sorted { $0.convert($0.bounds, to: nil).minX < $1.convert($1.bounds, to: nil).minX }
            guard let table = tables.last, row < table.numberOfRows else { return log("no list with row \(row)") }
            let rect = table.rect(ofRow: row)
            let centre = table.convert(NSPoint(x: rect.midX, y: rect.midY), to: nil)
            let flags: NSEvent.ModifierFlags = parts.contains("cmd") ? .command : parts.contains("shift") ? .shift : []
            mouse(.leftMouseDown, at: centre, flags: flags)
            mouse(.leftMouseUp, at: centre, flags: flags)
            try? await Task.sleep(for: .milliseconds(300))
            log("list rows \(table.numberOfRows), selected \(Array(table.selectedRowIndexes))")
        case "notify":
            // What `userNotificationCenter(_:didReceive:)` does with a click on a notification about `rest`.
            model.notificationTapped(instance: rest)
            state.bringForward()
        default:
            log("unknown step \(verb)")
        }
    }

    // MARK: Keys

    private static let codes: [String: (UInt16, String)] = [
        "return": (36, "\r"), "down": (125, "\u{F701}"), "up": (126, "\u{F700}"), ".": (47, "."), "slash": (44, "/"),
        "escape": (53, "\u{1B}"), "a": (0, "a"), "n": (45, "n"), "N": (45, "N"), "d": (2, "d"), "r": (15, "r"),
        "e": (14, "e"), "E": (14, "E"), "y": (16, "y"), "Y": (16, "Y"), "delete": (51, "\u{7F}"),
        "tab": (48, "\t"), "w": (13, "w"), "t": (17, "t"), "f": (3, "f"),
    ]

    /// The floating panel with this title, drawn by `screencapture -l` from the terminal running this, as `capture` does.
    private static func capturePanel(titled title: String, as name: String, dir: URL) async {
        try? await Task.sleep(for: .milliseconds(300))
        guard let panel = NSApp.windows.first(where: { $0.isVisible && $0.title == title }) else {
            return log("no panel \(title)")
        }
        log("\(title) \(Int(panel.frame.width))x\(Int(panel.frame.height)) at \(Int(panel.frame.minX)),\(Int(panel.frame.minY)) key=\(panel.isKeyWindow) active=\(NSApp.isActive) nonactivating=\(panel.styleMask.contains(.nonactivatingPanel))")
        // Drawn by `screencapture -l` from the terminal running this (glass included), as `capture` does.
        let ack = dir.appending(path: "\(name).ack")
        try? FileManager.default.removeItem(at: ack)
        log("CAPTURE \(name) \(panel.windowNumber)")
        let start = Date()
        while !FileManager.default.fileExists(atPath: ack.path), Date().timeIntervalSince(start) < 5 {
            try? await Task.sleep(for: .milliseconds(50))
        }
    }

    private static func key(_ combo: String, literal: Bool = false) {
        guard let window else { return log("no window") }
        var flags: NSEvent.ModifierFlags = []
        var name = combo
        if !literal {
            let parts = combo.split(separator: "+").map(String.init)
            name = parts.last ?? combo
            for part in parts.dropLast() {
                switch part {
                case "cmd": flags.insert(.command)
                case "shift": flags.insert(.shift)
                case "option": flags.insert(.option)
                case "ctrl": flags.insert(.control)
                default: break
                }
            }
        }
        let (code, characters) = codes[name] ?? (0, name)
        if code == 125 || code == 126 { flags.formUnion([.numericPad, .function]) }
        let ignoring = characters
        for type in [NSEvent.EventType.keyDown, .keyUp] {
            guard let event = NSEvent.keyEvent(with: type, location: .zero, modifierFlags: flags,
                                               timestamp: ProcessInfo.processInfo.systemUptime,
                                               windowNumber: window.windowNumber, context: nil,
                                               characters: characters, charactersIgnoringModifiers: ignoring,
                                               isARepeat: false, keyCode: code) else { continue }
            if literal {
                NSApp.postEvent(event, atStart: false)     // typing: through the queue and its monitors
            } else if type == .keyDown {
                // A combo: the app may be behind (a locked screen), where AppKit skips key equivalents, so they
                // are tried here in its order. The local monitors ("/") run first, as for a queued event.
                if let monitored = delegateMonitor?(event), monitored == nil {
                    log("key \(combo): taken by a monitor")
                } else {
                    log("key \(combo): \(send(event))")
                }
            }
        }
    }

    // MARK: Mouse

    /// The first message text view (in the window's order) whose text holds `text`, and where.
    private static func find(_ text: String) -> (MessageNSTextView, NSRange)? {
        guard let root = window?.contentView else { return nil }
        var found: (MessageNSTextView, NSRange)?
        walk(root) { view in
            guard found == nil, let view = view as? MessageNSTextView else { return }
            let range = (view.string as NSString).range(of: text)
            guard range.location != NSNotFound, let layout = view.layoutManager else { return }
            // A message's text views share their text: the one that lays this part of it out.
            let glyph = layout.glyphIndexForCharacter(at: range.location)
            let owner = layout.textContainer(forGlyphAt: glyph, effectiveRange: nil)?.textView as? MessageNSTextView
            found = (owner ?? view, range)
        }
        return found
    }

    /// `activate` was asked for: each capture takes the front again first (another app may have taken it since).
    private static var keepFront = false

    /// Activates the app and waits for its window to have the keys, then for it to redraw as the window in front.
    private static func comeToFront() async {
        for attempt in 0..<60 where !(NSApp.isActive && window?.isKeyWindow == true) {
            if attempt % 10 == 0 {
                NSApp.activate(ignoringOtherApps: true)
                window?.makeKeyAndOrderFront(nil)
            }
            try? await Task.sleep(for: .milliseconds(50))
        }
        try? await Task.sleep(for: .milliseconds(250))
    }

    private static func describe(_ view: NSView) -> String {
        "\(type(of: view))" + (view.subviews.isEmpty ? "" : "[" + view.subviews.map(describe).joined(separator: ", ") + "]")
    }

    /// The feed's scroll view: the one with the tallest document in the window.
    private static func feedScrollView(in root: NSView? = nil) -> NSScrollView? {
        guard let root = root ?? window?.contentView else { return nil }
        var views: [NSScrollView] = []
        walk(root) { view in if let scroll = view as? NSScrollView { views.append(scroll) } }
        return views.max(by: { ($0.documentView?.frame.height ?? 0) < ($1.documentView?.frame.height ?? 0) })
    }

    /// How many points of the view's height, as drawn now, hold a pixel that differs from its first one (the canvas):
    /// 0 only when no pixel row at all does, a blank view.
    private static func inkedRows(_ view: NSView) -> Int {
        guard let rep = view.bitmapImageRepForCachingDisplay(in: view.bounds) else { return 0 }
        view.cacheDisplay(in: view.bounds, to: rep)
        func rgba(_ x: Int, _ y: Int) -> [CGFloat]? {
            guard let color = rep.colorAt(x: x, y: y)?.usingColorSpace(.deviceRGB) else { return nil }
            return [color.redComponent, color.greenComponent, color.blueComponent, color.alphaComponent]
        }
        guard rep.pixelsHigh > 0, rep.pixelsWide > 0, let canvas = rgba(0, 0) else { return 0 }
        var rows = 0
        for y in 0..<rep.pixelsHigh {
            for x in stride(from: 0, to: rep.pixelsWide, by: 2) {
                guard let pixel = rgba(x, y) else { continue }
                if zip(pixel, canvas).map({ abs($0 - $1) }).reduce(0, +) > 0.1 { rows += 1; break }
            }
        }
        guard rows > 0 else { return 0 }
        return max(1, Int((Double(rows) * view.bounds.height / Double(rep.pixelsHigh)).rounded()))
    }

    private static func walk(_ view: NSView, _ visit: (NSView) -> Void) {
        visit(view)
        for sub in view.subviews { walk(sub, visit) }
    }

    /// The point in the window of the character at `index` in `view` (its middle, at the line's middle).
    private static func point(_ view: NSTextView, _ index: Int, end: Bool = false) -> NSPoint {
        let rect = view.firstRect(forCharacterRange: NSRange(location: index, length: 1), actualRange: nil)
        guard let window = view.window, rect != .zero else { return .zero }
        let inWindow = window.convertFromScreen(rect)
        return NSPoint(x: end ? inWindow.maxX - 1 : inWindow.minX + 1, y: inWindow.midY)
    }

    private static func mouse(_ type: NSEvent.EventType, at point: NSPoint, clicks: Int = 1, in target: NSWindow? = nil,
                              flags: NSEvent.ModifierFlags = []) {
        guard let window = target ?? window, let event = NSEvent.mouseEvent(with: type, location: point, modifierFlags: flags,
                                                         timestamp: ProcessInfo.processInfo.systemUptime,
                                                         windowNumber: window.windowNumber, context: nil,
                                                         eventNumber: 0, clickCount: clicks, pressure: 1) else { return }
        NSApp.postEvent(event, atStart: false)
    }

    /// A window behind others drops the click that would bring it forward: for this run the view under the point and
    /// those around it take it.
    private static func takeFirstMouse(at point: NSPoint, in window: NSWindow) {
        guard let root = window.contentView?.superview ?? window.contentView else { return }
        let accepts: @convention(block) (NSView, NSEvent?) -> Bool = { _, _ in true }
        let selector = #selector(NSView.acceptsFirstMouse(for:))
        var view = root.hitTest(point)
        log("click on \(view.map { String(describing: type(of: $0)).prefix(60) } ?? "-") key \(window.isKeyWindow)")
        while let shown = view {
            class_replaceMethod(type(of: shown), selector, imp_implementationWithBlock(accepts), "B@:@")
            view = shown.superview
        }
    }

    private static func send(_ type: NSEvent.EventType, at point: NSPoint, in window: NSWindow) {
        guard let event = NSEvent.mouseEvent(with: type, location: point, modifierFlags: [],
                                             timestamp: ProcessInfo.processInfo.systemUptime,
                                             windowNumber: window.windowNumber, context: nil,
                                             eventNumber: 0, clickCount: 1, pressure: 1) else { return }
        window.sendEvent(event)
    }

    private static func select(_ view: NSTextView, _ range: NSRange) {
        view.scrollRangeToVisible(range)
        view.window?.makeFirstResponder(view)
        view.setSelectedRange(range)
    }

    /// The menu a right-click there opens (NSTextView's own, then its delegate's items), without opening it.
    private static func contextMenuOf(_ view: NSTextView, _ range: NSRange) -> NSMenu? {
        guard let event = NSEvent.mouseEvent(with: .rightMouseDown, location: point(view, range.location),
                                             modifierFlags: [], timestamp: ProcessInfo.processInfo.systemUptime,
                                             windowNumber: view.window?.windowNumber ?? 0, context: nil,
                                             eventNumber: 0, clickCount: 1, pressure: 1) else { return nil }
        return view.menu(for: event)
    }

    private static func contextMenu(_ view: NSTextView, _ range: NSRange) {
        guard let menu = contextMenuOf(view, range) else { return log("no menu") }
        log("context menu: " + menu.items.map { $0.isSeparatorItem ? "|" : $0.title }.joined(separator: " · "))
    }

    private static func drag(_ view: NSTextView, _ range: NSRange) {
        view.scrollRangeToVisible(range)
        let start = point(view, range.location)
        let end = point(view, NSMaxRange(range) - 1, end: true)
        drag(from: start, to: end, steps: 4)
    }

    private static func drag(from start: NSPoint, to end: NSPoint, steps: Int = 6) {
        mouse(.leftMouseDown, at: start)
        for step in 1...steps {
            let t = CGFloat(step) / CGFloat(steps)
            mouse(.leftMouseDragged, at: NSPoint(x: start.x + (end.x - start.x) * t, y: start.y + (end.y - start.y) * t))
        }
        mouse(.leftMouseUp, at: end)
    }

    private static var menuObserver: NSObjectProtocol?

    /// Logs the next menu that opens (its titles, an item that is off in brackets) and closes it 1.5 s later, so a
    /// click that opens one never leaves the driver stuck in its tracking loop.
    private static func logNextMenu(_ what: String) {
        // A click that opened no menu left its observer armed: the next one replaces it, never stacks on it.
        if let observer = menuObserver { NotificationCenter.default.removeObserver(observer) }
        menuObserver = NotificationCenter.default.addObserver(forName: NSMenu.didBeginTrackingNotification, object: nil,
                                                              queue: .main) { note in
            nonisolated(unsafe) let tracked = note.object as? NSMenu
            MainActor.assumeIsolated {
                guard let menu = tracked else { return }
                log("\(what): " + menu.items.map { $0.isSeparatorItem ? "|" : $0.isEnabled ? $0.title : "[\($0.title)]" }
                    .joined(separator: " · "))
                if let observer = menuObserver { NotificationCenter.default.removeObserver(observer) }
                menuObserver = nil
                DispatchQueue.main.asyncAfter(deadline: .now() + 1.5) { menu.cancelTracking() }
            }
        }
    }

    private static func rightClick(_ view: NSTextView, _ range: NSRange) {
        logNextMenu("context menu")
        let at = point(view, range.location + range.length / 2)
        mouse(.rightMouseDown, at: at)
        mouse(.rightMouseUp, at: at)
    }

    // MARK: Menus, buttons, screenshots

    /// What a click on a link, a tab or its menu does (the strip is SwiftUI, which a script cannot press):
    /// `tab open|behind|window <path>`, `tab show <n>` (1 is the chat's), `tab close|pin|popout|split|splitleft`
    /// on the tab in use, `tab unsplit`, `tab reopen`, `tab pick`.
    private static func tab(_ rest: String, state: MacState) {
        let (verb, what) = split(rest)
        let model = state.tabs.model
        switch verb {
        case "open", "behind", "window":
            guard let chat = state.shell.screen, let openWindow = state.openWindow else { return log("no chat") }
            LinkWindows.follow(what, instance: chat.instance, cid: chat.chat.ref.cid, archived: chat.archived,
                               click: verb == "open" ? .tab : verb == "behind" ? .background : .window,
                               fromChat: true, using: openWindow)
        case "meeting": state.openTab(.meeting(id: what))
        case "thread", "threadbehind":
            // Open in New Tab, and a Command-click, on the nth thread of the instance in use.
            guard let name = state.shownSelection?.instance, let ids = state.store?.threads(name)?.threads.map(\.id),
                  let n = Int(what), ids.indices.contains(n - 1) else { return log("no thread \(what)") }
            state.openInTab(ChatSelection(name, .thread(ids[n - 1])), background: verb == "threadbehind")
        case "show": model.select(position: Int(what) ?? 1)
        case "reopen": state.reopenTab()
        case "place", "placebehind":
            // Open in New Tab, and a Command-click, on a section's row of the sidebar.
            guard let place = SidebarPlace(tabName: what) else { return log("no section \(what)") }
            state.openInTab(place, background: verb == "placebehind")
        case "hover":
            // The pointer at rest over the nth tab (a script's pointer moves nothing in a window behind others).
            state.tabs.hovered = (Int(what)).flatMap { model.tabs.indices.contains($0 - 1) ? model.tabs[$0 - 1].id : nil }
        case "icon":
            state.tabs.iconFor = state.tabs.target?.id
        case "seticon":
            if let target = state.tabs.target { model.setIcon(target.id, TabIcon(symbol: what, tint: .orange)) }
        case "unsplit": model.unsplit()
        case "pick": state.tabs.picking = true
        default:
            guard let target = state.tabs.target else { return log("no tab in use") }
            switch verb {
            case "close": state.tabs.close(target.id)
            case "pin": model.setPinned(target.id, !target.pinned)
            case "popout": state.popOut(target.id)
            case "split": model.split(target.id, side: .trailing)
            case "splitleft": model.split(target.id, side: .leading)
            default: return log("tab: no \(verb)")
            }
        }
        logTabs(state)
    }

    private static func logTabs(_ state: MacState) {
        let model = state.tabs.model
        let row = model.tabs.map { tab in
            (model.visible.contains(tab.id) ? "[" : "") + (tab.pinned ? "*" : "") + tab.title
                + (state.changed(tab) ? "•" : "") + (model.visible.contains(tab.id) ? "]" : "")
        }
        log("tabs: \(model.homeVisible ? "[home]" : "home") \(row.joined(separator: " ")) | split "
            + "\(state.tabs.splitShown ? "\(model.besideSide) \(model.besideFraction)" : "no") sidebar \(state.sidebarPlace) at \(state.shownSelection.map { "\($0.instance)/\($0.ref?.seenID ?? "-")" } ?? "-") "
            + "polling \(([state.shell] + state.tabs.shells.values).compactMap(\.screen).filter(\.chat.isPolling).map { $0.chat.ref.seenID ?? "-" }) first "
            + "\(window?.firstResponder.map { String(describing: type(of: $0)) } ?? "-")")
    }

    /// The nth tab's centre in the window, from its top left corner.
    /// Where the nth tab (from 1) is drawn, from the window's top left corner.
    private static func tabCentre(_ n: Int, state: MacState) -> CGPoint? {
        guard let window, state.tabs.model.tabs.indices.contains(n - 1),
              let middle = state.tabs.anchors.middle(of: state.tabs.model.tabs[n - 1].id, in: window) else { return nil }
        return CGPoint(x: middle.x, y: (window.contentView?.superview?.bounds.height ?? window.frame.height) - middle.y)
    }

    private static func menuItem(_ title: String, in menu: NSMenu?) -> NSMenuItem? {
        for item in menu?.items ?? [] {
            if item.title == title { return item }
            if let found = menuItem(title, in: item.submenu) { return found }
        }
        return nil
    }

    private static func textView(in view: NSView?) -> NSTextView? {
        guard let view else { return nil }
        if let text = view as? NSTextView { return text }
        for sub in view.subviews { if let found = textView(in: sub) { return found } }
        return nil
    }

    private static func firstComposer(in view: NSView?) -> ComposerNSTextView? {
        guard let view else { return nil }
        if let field = view as? ComposerNSTextView { return field }
        for sub in view.subviews { if let found = firstComposer(in: sub) { return found } }
        return nil
    }

    private static func descendants(of view: NSView?) -> [NSView] {
        guard let view else { return [] }
        return [view] + view.subviews.flatMap { descendants(of: $0) }
    }

    private static func control(_ title: String, in view: NSView?) -> NSView? {
        guard let view else { return nil }
        if let button = view as? NSButton,
           button.title.contains(title) || button.accessibilityLabel()?.contains(title) == true { return button }
        // A toolbar item is no NSButton: found by its tooltip.
        if view.toolTip?.contains(title) == true { return view }
        for sub in view.subviews { if let found = control(title, in: sub) { return found } }
        return nil
    }

    /// The window's own drawing (works on a locked screen, where the window server captures nothing).
    private static func shot(_ name: String, dir: URL) {
        guard let window, let frame = window.contentView?.superview ?? window.contentView else {
            return log("no window to shoot")
        }
        let url = dir.appending(path: "\(name).png")
        guard let rep = frame.bitmapImageRepForCachingDisplay(in: frame.bounds) else { return log("no bitmap") }
        frame.cacheDisplay(in: frame.bounds, to: rep)
        do {
            try rep.representation(using: .png, properties: [:])?.write(to: url)
            log("shot \(url.path)")
            // A sheet is a window of its own: shot beside the window.
            if let sheet = window.attachedSheet, let view = sheet.contentView?.superview ?? sheet.contentView,
               let sheetRep = view.bitmapImageRepForCachingDisplay(in: view.bounds) {
                view.cacheDisplay(in: view.bounds, to: sheetRep)
                let sheetURL = dir.appending(path: "\(name)-sheet.png")
                try sheetRep.representation(using: .png, properties: [:])?.write(to: sheetURL)
                log("shot \(sheetURL.path)")
            }
        } catch {
            log("shot failed: \(error)")
        }
    }

    // MARK: Keys, as AppKit routes them: the key window's views, then the menu bar, then the first responder

    private static func send(_ event: NSEvent) -> String {
        guard let main = window else { return "no window" }
        let window = main.attachedSheet ?? main             // a sheet takes the keys while it is up
        if window.performKeyEquivalent(with: event) { return "view key equivalent" }
        if NSApp.mainMenu?.performKeyEquivalent(with: event) == true { return "menu key equivalent" }
        window.sendEvent(event)
        return "first responder"
    }
}
/// A window that stays where it is put, off every screen (AppKit moves a titled window back onto one when it is ordered
/// in): `settingsshot` draws Settings there without showing anything to the operator.
private final class OffscreenWindow: NSWindow {
    override func constrainFrameRect(_ frameRect: NSRect, to screen: NSScreen?) -> NSRect { frameRect }
}
/// The pointer of `rowdrag`: a drag over the window that no mouse makes.
@MainActor
private final class ScriptedDrag: NSObject, NSDraggingInfo {
    let draggingDestinationWindow: NSWindow?
    let draggingLocation: NSPoint
    let draggingPasteboard: NSPasteboard
    let draggingSource: Any?
    let draggingSourceOperationMask: NSDragOperation = [.move, .copy, .generic]
    let draggedImageLocation = NSPoint.zero
    let draggedImage: NSImage? = nil
    let draggingSequenceNumber = 4_711
    var draggingFormation = NSDraggingFormation.default
    var animatesToDestination = false
    var numberOfValidItemsForDrop = 1
    let springLoadingHighlight = NSSpringLoadingHighlight.none

    init(window: NSWindow, point: NSPoint, board: NSPasteboard, source: Any?) {
        (draggingDestinationWindow, draggingLocation, draggingPasteboard, draggingSource) = (window, point, board, source)
    }

    func slideDraggedImage(to screenPoint: NSPoint) {}
    func resetSpringLoading() {}
    func enumerateDraggingItems(options: NSDraggingItemEnumerationOptions = [], for view: NSView?,
                                classes classArray: [AnyClass],
                                searchOptions: [NSPasteboard.ReadingOptionKey: Any] = [:],
                                using block: (NSDraggingItem, Int, UnsafeMutablePointer<ObjCBool>) -> Void) {}
}
#endif
