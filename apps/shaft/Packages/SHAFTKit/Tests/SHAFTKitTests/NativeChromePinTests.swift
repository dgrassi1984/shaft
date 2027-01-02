import Foundation
import Testing

/// The operator's three decisions of 2026-11-04 live in view code a unit test cannot draw, so these pin the source: each
/// one catches removal of the pinned source, not broken behaviour. The frames check how it behaves.
struct NativeChromePinTests {
    private func shared(_ path: String) throws -> String {
        let app = URL(filePath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
            .deletingLastPathComponent().deletingLastPathComponent()
        return try String(contentsOf: app.appending(path: path), encoding: .utf8)
    }

    @Test func pushedCyclesPagesHaveAMacBackButton() throws {
        let detail = try shared("Shared/Cycles/CycleDetailView.swift")
        let panel = try shared("Shared/Cycles/CyclesPanel.swift")
        let plans = try #require(panel.range(of: "struct CyclePlansView: View"))
        for page in [detail, String(panel[plans.lowerBound...])] {
            #expect(page.contains(#"symbol: "chevron.left", label: "Back", action: { dismiss() }"#))
            #expect(page.contains(".inspectorPage()"))
        }
    }

    @Test func theMeetingMenuAppearsOnce() throws {
        let source = try shared("macOS/SHAFTApp.swift")
        #expect(source.components(separatedBy: #"CommandMenu("Meeting")"#).count - 1 == 1)
    }

    /// Bug (2026-11-30): Meetings opened in a window of its own on the Mac and over the whole screen on the iPhone and
    /// iPad, and Reminders as a sheet, where a sidebar row is a destination shown in the chat's pane.
    @Test func meetingsAndRemindersShowWhereAChatDoes() throws {
        let mac = try shared("macOS/MacRoot.swift")
        #expect(mac.contains("case .meetings:"))
        #expect(mac.contains("case .reminders:"))
        #expect(!mac.contains("RemindersScreen(client: store.client, focus: model.openReminder) {"))
        let ios = try shared("iOS/IOSRoot.swift")
        #expect(!ios.contains(".fullScreenCover("))
        #expect(!ios.contains(".sheet(isPresented: $reminders"))
        #expect(ios.contains("NavigationStack(path: phonePath)"))
        #expect(ios.contains("case .place(.meetings): meetingsScreen(.stack)"))
        #expect(ios.contains("case .meetings: meetingsScreen(.pane)"))
        // The chat header's Meetings button opened the window; Meetings is the sidebar's row now.
        #expect(try !shared("Shared/Chat/ChatScreen.swift").contains("MeetingsWindow.windowID"))
        // The Mac keeps a window of their own as an extra: the row's menu and the Meeting menu.
        #expect(try shared("Shared/Root/SessionViews.swift").contains(#"Button("Open in New Window", action: meetingsWindow)"#))
        #expect(try shared("macOS/Meetings/MeetingMenu.swift").contains(#"Button("Open Meetings in New Window", action: openWindow)"#))
    }

    /// Bug (2026-12-22): the phone pushed each sidebar destination with a `navigationDestination(isPresented:)` of its own.
    /// On a busy device SwiftUI could read those bindings and redraw the pushed screen without end, the app frozen.
    /// One `navigationDestination(item:)` for all left Work's detail over the page opened from it.
    @Test func thePhonePushesEveryDestinationThroughItsPath() throws {
        let ios = try shared("iOS/IOSRoot.swift")
        let start = try #require(ios.range(of: "private var phone: some View"))
        let end = try #require(ios.range(of: "\n    }\n", range: start.upperBound..<ios.endIndex))
        let phone = ios[start.lowerBound..<end.lowerBound]
        #expect(phone.contains("NavigationStack(path: phonePath)"))
        #expect(!phone.contains(".navigationDestination(isPresented:"))
        #expect(!phone.contains(".navigationDestination(item:"))
    }

    /// Bug (2026-12-24): the phone's button at the top left brought the conversations up from the bottom, at half height.
    /// They come from the button's side, at full height; and with no sheet its presentation cannot hang on their list, as
    /// it did for a minute (2026-12-23). Over a pushed screen a swipe to the right is Back, not the drawer.
    @Test func thePhonesConversationsAreADrawerNotASheet() throws {
        let ios = try shared("iOS/IOSRoot.swift")
        #expect(ios.contains("PhoneDrawer(isOpen: $switching, opens: place == .chat && path.isEmpty)"))
        #expect(!ios.contains(".sheet(isPresented: $switching)"))
        #expect(!ios.contains(".presentationDetents("))
    }

    /// Bug (2026-12-01): on the Mac the Reminders `List` (an NSTableView) inserted the rows that loaded after it appeared
    /// at its 24 pt estimate and never measured them again until the window was resized: only each title showed, its
    /// details and Done/Snooze/Cancel cut off. The Mac lays them out in a ScrollView; iOS keeps its List, which sizes.
    @Test func macRemindersAreNotAnAppKitList() throws {
        let source = try shared("Shared/Reminders/RemindersScreen.swift")
        let mac = try #require(source.range(of: "// macOS List rows inserted after loading"))
        let block = String(source[mac.lowerBound...].prefix(600))
        #expect(block.contains("ScrollView {"))
        #expect(block.contains("LazyVStack("))
        #expect(!block.contains("List {"))
    }

    @Test func reminderRowsOpenLinks() throws {
        let source = try shared("Shared/Reminders/RemindersScreen.swift")
        let start = try #require(source.range(of: "private struct ReminderRow"))
        let end = try #require(source.range(of: "private struct NewReminderForm"))
        let row = source[start.lowerBound..<end.lowerBound]
        #expect(row.contains("Text(TextLinks.attributed(reminder.title))"))
        #expect(row.contains("Text(TextLinks.attributed(body))"))
        #expect(row.contains("linkControl(links)\n"))
        #expect(row.contains("openURL(url)"))
    }

    /// Bug (2026-11-30): the launch voice report asked AVSpeechSynthesisVoice for its voices on the main thread, which on
    /// iOS 27 waits for the main thread itself: the app froze for good right after pairing.
    @Test func installedVoicesAreNeverReadOnTheMainThread() throws {
        let source = try shared("Packages/SHAFTKit/Sources/SHAFTKit/Voice/VoiceAudio.swift")
        #expect(source.contains("await Task.detached(priority: .utility) { reportHere() }.value"))
        #expect(source.contains("public static func report() async -> [VoicesResponse.AvailableVoice]"))
    }

    /// Bug 2026-12-06: the iPhone locked itself while dictating. Keep it awake through refinement too.
    @Test func dictationKeepsTheIPhoneAwake() throws {
        #expect(try shared("Shared/Composer/FieldDictation.swift").contains(
            "phase != .idle ? ScreenAwake.shared.hold(awakeReason) : ScreenAwake.shared.release(awakeReason)"))
        #expect(try shared("iOS/SHAFTApp.swift").contains("isIdleTimerDisabled"))
    }

    @Test func cycleConfidenceRemovesOnlyTheWholeNumbersDecimalSuffix() throws {
        let source = try shared("Shared/Cycles/CycleDetailView.swift")
        let format = ##"String($0).replacingOccurrences(of: #"\.0$"#, with: "", options: .regularExpression)"##
        #expect(source.contains(format))
    }

    @Test func anImprovementReadErrorIsShownBeforeTheNoPlanState() throws {
        let source = try shared("Shared/Cycles/CyclesPanel.swift")
        #expect(source.contains("if !plan.improvementError.isEmpty { Text(plan.improvementError).foregroundStyle(Color.danger) }"))
        #expect(source.contains("else if let improvement = plan.improvement"))
    }

    @Test func openingADocumentReturnsThePanelToDocuments() throws {
        #expect(try shared("Shared/Chat/ChatScreenModel.swift").contains("sidePanel = .documents"))
    }

    /// Bug (2026-11-15, the App Store screenshots): the sidebar titles took layout priority and the iOS timestamps had no
    /// fixed size, so on iPad a thread's time wrapped one digit per line. Every sidebar stamp keeps its own width.
    @Test func sidebarTimestampsAreNeverSqueezedByTheTitle() throws {
        let source = try shared("Shared/Root/SessionViews.swift")
        let stamp = "Text(SidebarStamp.text(last)).font(Design.Text.metadata).foregroundStyle(Color.textSecondary)"
        let sites = source.components(separatedBy: stamp).dropFirst()
        #expect(sites.count == 3)
        for site in sites {
            #expect(site.trimmingCharacters(in: .whitespacesAndNewlines).hasPrefix(".fixedSize()"))
        }
        #expect(source.contains("static let threadTrailing: CGFloat = 8"))
        for line in source.split(separator: "\n") where line.contains("static let threadTrailing") {
            #expect(!line.contains("compose + chevron"))
        }
        #expect(source.contains(".padding(.trailing, SidebarMetrics.threadTrailing)"))
    }

    /// Bug (2026-12-30): on the Mac, Pinned rows kept 34 pt free for buttons they don't have, and on every platform a
    /// long title cut the instance name to two letters.
    @Test func pinnedRowsGiveInstanceNamesRoom() throws {
        let source = try shared("Shared/Root/SessionViews.swift")
        #expect(!source.contains("pinTrailing"))
        let viewStart = try #require(source.range(of: "struct PinnedRowView: View"))
        let view = source[viewStart.upperBound...]
        let viewEnd = try #require(view.range(of: "\n}\n"))
        let body = view[..<viewEnd.lowerBound]
        #expect(body.contains(".padding(.trailing, SidebarMetrics.threadTrailing)"))
        #expect(!body.contains("compose"))
        #expect(!body.contains("chevron"))

        let names = body.components(separatedBy: "Text(pin.instance)").dropFirst()
        #expect(names.count == 2)
        for name in names {
            #expect(name.hasPrefix(
                ".font(Design.Text.metadata).foregroundStyle(Color.textSecondary)\n"
                    + "                .lineLimit(1)\n                .layoutPriority(2)"
            ))
        }
        #expect(body.contains(
            "Text(pin.title).font(.subheadline).fontWeight(changed ? .bold : .medium).lineLimit(1)\n"
                + "                .layoutPriority(1)"
        ))
    }

    /// Bug 2026-12-02: thread rows were indented one state column under the instance, wasting sidebar width.
    @Test func threadRowsAreNotIndented() throws {
        let source = try shared("Shared/Root/SessionViews.swift")
        let viewStart = try #require(source.range(of: "struct ThreadRowView: View"))
        let view = source[viewStart.upperBound...]
        let viewEnd = try #require(view.range(of: "\n}\n"))
        let body = view[..<viewEnd.lowerBound]
        #expect(!body.contains(".padding(.leading, SidebarMetrics.nameIndent)"))
        #expect(body.contains("ThreadRail"))

        let rowStart = try #require(source.range(of: "private func threadRowBody("))
        let row = source[rowStart.upperBound...]
        let rowEnd = try #require(row.range(of: "\n    }\n"))
        #expect(row[..<rowEnd.lowerBound].contains(
            ".listRowInsets(group == nil ? SidebarMetrics.rowInsets : SidebarMetrics.threadInsets)"
        ))
    }

    /// Bug (2026-12-26): today's Co-work was drawn as a thread nested under Unread instead of a top-level Co-work row.
    @Test func todaysCoworkIsATopLevelSidebarRow() throws {
        let sections = try shared("Shared/Root/SidebarSections.swift")
        let coworkStart = try #require(sections.range(of: "struct CoworkRow: View"))
        let coworkTail = sections[coworkStart.upperBound...]
        let coworkEnd = try #require(coworkTail.range(of: "\n}\n"))
        let cowork = coworkTail[..<coworkEnd.lowerBound]
        #expect(cowork.contains(#"Label("Co-work","#))
        #expect(!cowork.contains("ThreadRail"))

        let session = try shared("Shared/Root/SessionViews.swift")
        #expect(session.contains("if group == nil {\n            CoworkRow(thread: thread,"))
        let rowStart = try #require(session.range(of: "private func threadRowBody("))
        let rowTail = session[rowStart.upperBound...]
        let rowEnd = try #require(rowTail.range(of: "\n    }\n"))
        let row = rowTail[..<rowEnd.lowerBound]
        #expect(row.contains(".listRowInsets(group == nil ? SidebarMetrics.rowInsets : SidebarMetrics.threadInsets)"))

        let browseStart = try #require(session.range(of: "@ViewBuilder private var browseRows: some View"))
        let browseTail = session[browseStart.upperBound...]
        let browseEnd = try #require(browseTail.range(of: "\n    }\n"))
        let browse = browseTail[..<browseEnd.lowerBound]
        let unread = try #require(browse.range(of: "UnreadRow("))
        let coworkRows = try #require(browse.range(of: "SidebarCowork.rows"))
        let starter = try #require(browse.range(of: "SidebarCowork.starter(in: store, today: todayCowork)"))
        let work = try #require(browse.range(of: "WorkSidebarRow("))
        #expect(unread.lowerBound < coworkRows.lowerBound)
        #expect(coworkRows.lowerBound < starter.lowerBound)
        #expect(starter.lowerBound < work.lowerBound)
        let starterRow = browse[starter.lowerBound..<work.lowerBound]
        #expect(starterRow.contains("CoworkRow(thread: nil"))
        #expect(starterRow.contains("store.openCowork(name) { selection = ChatSelection(name, $0) }"))
        #expect(starterRow.contains(".disabled(store.creatingThread.contains(name))"))
        #expect(try shared("macOS/QuickOpenPanel.swift").contains("filter { !$0.isEmptyCowork }"))
    }

    /// Bug (iPad, 2026-12-17): the heartbeat footer's rings sat 16 pt left of the rows' marks (the list's own margin
    /// went uncounted), the dots and the thread-count badge pushed times and pinned rows' instance names out of their
    /// column, a group header's chevron sat right of its instance's, the chat composer's keyboard lifted the footer over
    /// the rows, and the translucent thread rail darkened at every row joint.
    @Test func theIPadSidebarKeepsItsColumns() throws {
        let source = try shared("Shared/Root/SessionViews.swift")
        #expect(source.contains(".contentMargins(.horizontal, SidebarMetrics.listMargin, for: .scrollContent)"))
        #expect(source.contains("static let contentLeading: CGFloat = listMargin + rowInsets.leading"))
        #expect(source.components(separatedBy: "UnreadDotSlot(unread:").count - 1 == 3)
        #expect(source.contains(".ignoresSafeArea(.keyboard, edges: searchFocused ? [] : .bottom)"))
        #expect(source.contains(".frame(width: SidebarMetrics.chevron)\n                #endif"))
        #expect(source.contains("Color.elevated.mix(with: Color.textTertiary, by: 0.5)"))
        let footer = try shared("Shared/Root/HeartbeatFooter.swift")
        #expect(footer.contains(".padding(.horizontal, SidebarMetrics.listMargin + SidebarMetrics.fillInset)"))
        #expect(footer.contains(".frame(width: SidebarMetrics.state)"))
        let whatsNew = try shared("Shared/Root/WhatsNew.swift")
        #expect(whatsNew.contains(".padding(.horizontal, SidebarMetrics.contentLeading)"))
    }

    @Test func theSidePanelUsesASystemSegmentedControl() throws {
        #expect(try shared("Shared/Cycles/SidePanel.swift").contains(".pickerStyle(.segmented)"))
    }

    /// Bug: an AppKit text view holding the keyboard left the Quick Look panel saying "No items selected".
    @Test func theMacPreviewsFilesWithoutTheResponderChain() throws {
        let preview = try shared("Shared/Attachments/FilePreviewView.swift")
        #expect(preview.contains("QLPreviewView"))
        let app = URL(filePath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
            .deletingLastPathComponent().deletingLastPathComponent()
        for directory in ["Shared", "macOS", "iOS"] {
            let files = try #require(FileManager.default.enumerator(
                at: app.appending(path: directory), includingPropertiesForKeys: nil
            ))
            for case let file as URL in files where file.pathExtension == "swift" {
                if file.lastPathComponent == "FilePreviewView.swift" { continue }
                let source = try String(contentsOf: file, encoding: .utf8)
                #expect(!source.contains(".quickLookPreview("), "Unexpected preview modifier in \(file.path)")
            }
        }
    }

    /// A whole row taller than four screens never crossed the old visibility threshold.
    @Test func theDotClearsAtTheEndOfTheNewestRowHoweverLongItIs() throws {
        let source = try shared("Shared/Feed/FeedView.swift")
        #expect(!source.contains("threshold: 0.25"))
        #expect(source.contains("if let newest, row.id == newest {"))
        #expect(source.contains(".id(newest)"))
        #expect(source.contains(".onScrollVisibilityChange { visible in"))
        // Both lost the dot in the simulator: a report from the row that was newest spoke for the new one, and a cancelled
        // seen held its version until its task noticed, so the send for the new row was refused.
        #expect(source.contains("@State private var endOnScreen: String?"))
        #expect(source.contains(".onChange(of: newest != nil && endOnScreen == newest, initial: true)"))
        let chat = try shared("Shared/Chat/ChatScreen.swift")
        let stop = try #require(chat.range(of: "private func stopMarkingSeen()"))
        #expect(chat[stop.upperBound...].prefix(120).contains("seenVersion = nil"))
        // A retry must not outlive the chat being watched.
        #expect(chat.contains("if watched { markSeen() } else { stopMarkingSeen() }"))
    }

    /// Bug: on the Mac a chat read in a window shown beside another app's kept its unread dot until the operator clicked
    /// into SHAFT: seen needed the window in front (key, app active), though the chat was on screen and watched.
    @Test func aChatShownBesideAnotherAppIsMarkedSeen() throws {
        let chat = try shared("Shared/Chat/ChatScreen.swift")
        let markSeen = try #require(chat.range(of: "private func markSeen()"))
        let guardLine = chat[markSeen.upperBound...].prefix(200)
        #expect(guardLine.contains("guard chat.confirmed, !chat.isEarlier, watched, newestOnScreen,"), "\(guardLine)")
        #expect(!chat.contains("inFront"), "seen must not wait for the window to be in front")
        let mac = try shared("macOS/MacRoot.swift")
        #expect(!mac.contains("chatInFront"))
        #expect(mac.contains(".environment(\\.scenePhase, presence.phase == .background ? .background : .active)"))
    }

    /// Bug: thumbs showed only on the last answer, so a message sent proactively had none; and a turn that failed with no
    /// text asked for a rating of nothing.
    @Test func theThumbsAreInEveryFooterWithSomethingToRate() throws {
        let source = try shared("Shared/Feed/FeedItemViews.swift")
        let footer = try #require(source.range(of: "struct AnswerFooter"))
        let body = source[footer.lowerBound...]
        let thumb = try #require(body.range(of: #"ThumbButton(thumb: "up""#))
        let before = body[..<thumb.lowerBound]
        #expect(!before.contains("if keepActions || rating != nil {"))
        #expect(before.hasSuffix("if rateable {\n                    // Always here, on every message and answer: never only on hover or in a menu (2026-11-04).\n                    "))
        #expect(source.contains("rateable: !answer.content.isEmpty"))
    }

    /// Bug: on the Mac the last turn had Copy and Reply before the thumbs and every other turn after them.
    @Test func theMacsFooterIsInOneOrder() throws {
        let source = try shared("Shared/Feed/FeedItemViews.swift")
        let footer = try #require(source.range(of: "struct AnswerFooter"))
        let body = source[footer.lowerBound...]
        let thumb = try #require(body.range(of: #"ThumbButton(thumb: "up""#))
        let hover = try #require(body.range(of: "HoverActions(source: source, file: replyTo, shown: hovering"))
        #expect(thumb.lowerBound < hover.lowerBound)
        let row = body[..<thumb.lowerBound]
        #expect(row.contains("#if os(iOS)\n                if keepActions && !source.isEmpty {"))
        #expect(!body.contains("if !keepActions && !source.isEmpty { HoverActions"))
    }

    @Test func forkFollowsReplyInTheMessageActions() throws {
        let source = try shared("Shared/Feed/FeedItemViews.swift")
        let footer = try #require(source.range(of: "struct AnswerFooter"))
        let hover = try #require(source.range(of: "struct HoverActions"))
        let body = source[footer.lowerBound..<hover.lowerBound]
        #expect(body.contains("#if os(iOS)\n                if keepActions && !source.isEmpty {\n" +
                              "                    CopyButton(text: source)\n" +
                              "                    if !screen.archived && !asksReply { ReplyIcon(source: source, file: replyTo) }\n" +
                              "                    if let key, !screen.archived { ForkIcon(key: key) }\n                }"))
        #expect(source[hover.lowerBound...].contains("Group {\n                CopyButton(text: source).help(\"Copy\")\n" +
                                                     "                if reply && !screen.archived { ReplyIcon(source: source, file: file) }\n" +
                                                     "                if let key, !screen.archived { ForkIcon(key: key) }\n            }"))
        #expect(body.contains("HoverActions(source: source, file: replyTo, shown: hovering, key: key"))
        #expect(source.contains("HoverActions(source: turn.text, shown: hovering, key: turn.key)"))
        #expect(source.contains("keepActions: answer.last, key: answer.key, hovering: hovering"))
        #expect(source.contains("keepActions: asking, key: message.key, hovering: hovering"))
    }

    /// Bug: the title sat bare on the scrolling text, then in a capsule with its text in the curve.
    @Test func theTitleHasItsOwnCapsule() throws {
        let source = try shared("Shared/Chat/ChatScreen.swift")
        #expect(source.contains(".frame(minHeight: Design.Header.height)"))
        #expect(source.contains(".glassSurface(in: Capsule())"))
        #expect(source.contains(".padding(.horizontal, Design.Header.titleInset)"))
        #expect(try shared("Shared/Design/Design.swift").contains("static let titleInset: CGFloat = 16"))
    }

    /// Bug: the system's edge left a blurred half line under the bar, its opaque band sliced the last line beside Latest,
    /// and Reduce Transparency hit a hard cut. One plain fade, the same everywhere.
    @Test func theFeedEndsInOnePlainFade() throws {
        let screen = try shared("Shared/Chat/ChatScreen.swift")
        #expect(screen.contains(".scrollEdgeEffectHidden(true, for: .all)"))
        #expect(!screen.contains("scrollEdgeEffectStyle"))
        #expect(!screen.contains("scrollEdgeEffectHidden(reduceTransparency"))
        #expect(!screen.contains(".safeAreaBar"))
        #expect(screen.contains(".feedFloor()"))
        let design = try shared("Shared/Design/Design.swift")
        #expect(design.contains("static let fade: CGFloat = 32"))
        // At rest the last line stands clear of the fade: the foot (the feed's end, scrolled to by id) is the margin.
        let feed = try shared("Shared/Feed/FeedView.swift")
        #expect(feed.contains(".feedEdges(pillVisible: end.pill != nil) {"))
        #expect(feed.contains(".padding(.top, metrics.fade)"))
        #expect(feed.contains("Color.clear.frame(height: max(metrics.fade - style.spacing.turn + 1, 1)).id(Self.bottomID)"))
    }

    /// Bug: the 3 pt bar ran past the time and icons to the end of their 28 pt target.
    @Test func anAccentBarStopsAtItsContent() throws {
        let source = try shared("Shared/Feed/FeedItemViews.swift")
        #expect(source.contains(".padding(.bottom, -Design.Footer.slack)"))
        #expect(source.contains(".padding(.vertical, -Design.Footer.slack)"))
    }

    /// Bug: the shortcuts line appeared with focus and moved the composer and the feed.
    @Test func theComposersShortcutsAreATooltip() throws {
        let source = try shared("Shared/Composer/ComposerView.swift")
        #expect(source.contains(#".help("Return sends · Shift-Return new line · ⌘-Return queues after the reply")"#))
        #expect(!source.contains("HardwareKeyboard"))
    }

    /// Dictation: 🎙 sits beside the ways to send without displacing them, and what is sent is what the field shows
    /// (dictation stops, its last words kept, before the send reads the draft).
    @Test func dictationSitsBesideSendAndStopsBeforeASend() throws {
        let source = try shared("Shared/Composer/ComposerView.swift")
        let field = try #require(source.range(of: "modelButton\n                    DictateButton(dictation, text: draftText,"))
        let ways = try #require(source.range(of: "                        moreWaysToSend\n"))
        #expect(field.upperBound < ways.lowerBound)
        #expect(source.contains("guard await FieldDictation.finishForSend(in: chat, timeout: Self.sendRefinementTimeout),\n                      !chat.draft.isEmpty else { return }\n                await sendDraft(mode, looking: looking)"))
        #expect(source.contains("let completed = await FieldDictation.finishForSend(in: chat, timeout: Self.sendRefinementTimeout)\n                guard completed else { return }\n                let next = pendingSend.refinementFinished()\n                if case .sendNow(let sendMode) = next, !chat.draft.isEmpty {\n                    await sendDraft(sendMode, looking: looking)"))
        let button = try shared("Shared/Composer/DictateButton.swift")
        #expect(button.contains("if phase == .background { dictation.enteredBackground() }"))
        #expect(button.contains(".onDisappear { if pageChrome != .hidden { dictation.gone() } }"))
    }

    /// Bug 2026-12-11: on the Mac dictation stopped when another app's window covered SHAFT's (its presence calls that
    /// the background) and when another chat or pane was shown (the button went). Only iOS finishes dictation
    /// on backgrounding or when the chat's button goes away. On the Mac dictation belongs to the chat, and it says
    /// it listens while its chat is not on show.
    @Test func dictationOnTheMacGoesOnBehindAnotherWindowOrChat() throws {
        let button = try shared("Shared/Composer/DictateButton.swift")
        let stop = try #require(button.range(of: "if phase == .background { dictation.enteredBackground() }"))
        let guarded = try #require(button.range(of: "#if os(iOS)", options: .backwards, range: button.startIndex..<stop.lowerBound))
        #expect(!button[guarded.upperBound..<stop.lowerBound].contains("#endif"))
        #expect(!button[guarded.upperBound..<stop.lowerBound].contains("#else"))
        let source = try shared("Shared/Composer/FieldDictation.swift")
        #expect(source.contains("#if os(macOS)\n        if chat != nil { return }\n        #else\n        if backgroundTask != nil, phase == .refining { return }\n        #endif\n        stopNow()"))
        let composer = try shared("Shared/Composer/ComposerView.swift")
        #expect(composer.contains("private var dictation: FieldDictation { .of(chat) }"))
        #expect(composer.contains("private var dictation: FieldDictation { .of(screen.chat, answer: index) }"))
        #expect(!composer.contains("= FieldDictation()"))
        let mac = try shared("macOS/MacRoot.swift")
        #expect(mac.contains("!dictation.onShow, let chat = dictation.chat {\n                    DictationPill("))
        // Where nothing on screen could stop it any more, it stops: the window closed, unpaired, the thread ended.
        #expect(mac.contains("if closing {\n            polledStore?.flushDrafts()\n            Task { await FieldDictation.stopAny() }"))
        #expect(mac.contains(".onDisappear {\n            Task { await FieldDictation.stopAny() }"))
        #expect(try shared("Shared/Root/SessionViews.swift").contains("await FieldDictation.stop(in: chat(ended.instance, ref))"))
    }

    /// Reply cards are drawn by their place: with the same passage quoted twice, removing the card being dictated into
    /// sent the next words into the other card (review, 2026-12-11).
    @Test func removingAReplyCardStopsACardsDictationFirst() throws {
        let source = try shared("Shared/Composer/ComposerView.swift")
        #expect(source.contains("FieldDictation.stopAnswers(in: chat)\n                                    chat.removeQuote(at: index)"))
    }

    /// Bug 2026-12-11: only the composer's main field had 🎙, so the answer to a selection (↩ Reply) could not be
    /// dictated. Every field for words to an instance has it, and what is sent is what the field shows.
    @Test func everyFieldForWordsToAnInstanceCanBeDictated() throws {
        let composer = try shared("Shared/Composer/ComposerView.swift")
        let card = composer[try #require(composer.range(of: "struct QuoteCard: View {")).lowerBound...]
        #expect(card.contains("answerField\n                DictateButton(dictation, text: $quote.answer,"))
        for path in ["Shared/Documents/CommentViews.swift", "Shared/Cycles/CyclesPanel.swift", "Shared/Chat/ChatSheets.swift",
                     "Shared/Feed/QuestionCard.swift", "Shared/Feed/FeedRowsViews.swift",
                     "Shared/Settings/InstanceOrdersSection.swift", "Shared/Root/GroupContextView.swift"] {   // Contacts has no field: the operator asks his own instance
            let source = try shared(path)
            #expect(source.contains("DictateButton(dictation, text:"), "\(path) has no 🎙")
            #expect(source.contains("await dictation.finishForSend(timeout: .seconds(4))"), "\(path) sends while it still writes")
        }
    }

    /// 2027-01-02: the message a page wrote could not be dictated into. The words go in at the caret, and a Cancel while
    /// Send waits for the last of them sends nothing.
    @Test func aPagesMessageCanBeDictatedInto() throws {
        let page = try shared("Shared/Artifacts/PageMessageSheet.swift")
        #expect(page.contains("DictateButton(dictation, text: $draft.text, instance: instance)"))
        #expect(page.contains("dictation.editor = editor"))
        #expect(page.contains("guard draft.finishing else { return }"))
        #expect(page.contains("draft.finishing = false\n        dictation.stopNow()\n        cancel()"))
        #expect(page.components(separatedBy: "Button(\"Cancel\", action: stopAndCancel)").count == 3)
        // With nothing heard, the page's own text does not go in place of his words.
        #expect(page.contains("guard !dictating || finished && dictation.wroteWords else {\n                draft.heardNothing = true\n                return"))
        // The page changing under him closes the sheet only once his last words are in the text he can copy.
        let panel = try shared("Shared/Artifacts/ArtifactsPanel.swift")
        let wait = try #require(panel.range(of: "await draft.dictation.finishForSend(timeout: .seconds(4))"))
        let close = try #require(panel.range(of: "pendingPageChange = PageChange(editedText: draft.edited ? draft.text : nil,\n"))
        #expect(wait.upperBound < close.lowerBound)
        #expect(panel.contains("wordsMissing: !finished || !draft.dictation.wroteWords"))
    }

    /// 2027-01-02: a comment sent while dictating was lost when its sheet was swiped down before the last words came.
    @Test func aCommentWaitingForItsLastWordsOutlivesItsSheet() throws {
        let field = try shared("Shared/Composer/FieldDictation.swift")
        #expect(field.contains("if chat == nil, awaited > 0 { return }"))
        let comment = try shared("Shared/Documents/CommentViews.swift")
        #expect(comment.contains("guard !empty, heard || entry.gone else {"))
        // Covered and shown again, it is not gone: Send closes it.
        #expect(comment.components(separatedBy: ".onAppear { entry.gone = false }\n        .onDisappear { entry.gone = true }").count == 3)
        // With nothing heard, the first Send says so.
        #expect(comment.contains("let heard = !dictating || finished && dictation.wroteWords"))
    }

    /// Bug 2026-12-18: the model's name, 🎙 and Send stood beside the field and narrowed it, so a long message wrapped
    /// early beside an empty band. The field is a row of its own, over the controls'.
    @Test func theComposersTextHasItsWholeWidth() throws {
        let source = try shared("Shared/Composer/ComposerView.swift")
        #expect(source.contains("field(draftText)\n                HStack(spacing: 0) {\n                    attachMenu\n"))
        #expect(source.components(separatedBy: "field(draftText)").count == 2)
    }

    /// Bug: Queue after reply and Next cycle were hidden behind a long press on Send and the + menu.
    @Test func theWaysToSendAreVisibleBesideSendNotOnlyBehindALongPress() throws {
        let source = try shared("Shared/Composer/ComposerView.swift")
        #expect(source.contains("if !chat.draft.isEmpty {\n                        moreWaysToSend\n                    }\n                    primaryButton"))
        let menuStart = try #require(source.range(of: "private var moreWaysToSend: some View {"))
        let primaryStart = try #require(source.range(of: "private var primaryButton: some View {"))
        let menu = source[menuStart.lowerBound..<primaryStart.lowerBound]
        #expect(menu.contains("Menu {\n            sendModes\n        } label: {"))
        #expect(menu.contains(#"Image(systemName: "chevron.up")"#))
        #expect(menu.contains(#".accessibilityLabel("More ways to send")"#))
        #expect(menu.contains(#".help("More ways to send")"#))
        #expect(menu.contains(".disabled(sending)"))
        let sendStart = try #require(source.range(of: "private var sendButton: some View {"))
        let send = source[sendStart.lowerBound...]
        let macStart = try #require(send.range(of: "#if os(macOS)"))
        let macEnd = try #require(send.range(of: "#else"))
        let mac = send[macStart.upperBound..<macEnd.lowerBound]
        #expect(mac.contains("Button {\n                send(.now)\n            } label: {"))
        #expect(mac.contains(#"buttonFace("arrow.up", on: !chat.draft.isEmpty)"#))
        #expect(mac.contains(".buttonStyle(.plain)"))
        #expect(!mac.contains("Menu {"))
    }

    /// Bug: a change of text size with the keyboard up left an empty field's line at the old size: the capsule stayed tall,
    /// or the placeholder and the caret stood sliced at its top. Reproduced by the frames in the 2026-11-04 polish.
    @Test func anEmptyFieldFollowsTheTextSize() throws {
        let source = try shared("Shared/Platform/TextViews.swift")
        #expect(source.contains("registerForTraitChanges([UITraitPreferredContentSizeCategory.self])"))
        #expect(source.contains("guard let self, self.text.isEmpty else { return }"))
        #expect(source.contains("super.contentOffset = isScrollEnabled ? newValue : .zero"))
        #expect(source.contains("placeholder.topAnchor.constraint(equalTo: frameLayoutGuide.topAnchor"))
    }

    /// Bug: iOS's code and tables cut off at the block's edge with nothing to say more lay beyond.
    @Test func sidewaysBlocksFadeAtAnEdgeWithMore() throws {
        let source = try shared("Shared/Markdown/MarkdownView.swift")
        #expect(source.components(separatedBy: ".sidewaysFade()").count == 4)
    }

    /// Bugs: a sheet taller than its text; the chat showing through Earlier chats; the error twice on the iPad.
    @Test func sheetsFitAndCoverAndTheErrorShowsOnce() throws {
        // Editing has no Save step (autosave), so no stale-save sheet either.
        #expect(try !shared("Shared/Documents/DocumentDetailView.swift").contains(#"Button("Save")"#))
        #expect(try !shared("Shared/Documents/DocumentDetailView.swift").contains("StaleSaveSheet"))
        #expect(try shared("Shared/Chat/ChatSheets.swift").contains(".presentationBackground(Color.canvas)"))
        #expect(try shared("Shared/Root/SessionViews.swift").contains("if store.loaded, let error = store.error, error.message != store.listRead.failure {"))
    }

    /// Bug: without the sidebar's toggle, documents open in portrait left the iPad no way back to its chats.
    @Test func thePadKeepsTheSidebarsToggle() throws {
        #expect(try !shared("iOS/IOSRoot.swift").contains(".toolbar(removing:"))
    }

    @Test func aPinnedDocumentOffersPopout() throws {
        let pinned = try shared("Shared/Root/PinnedPage.swift")
        #expect(pinned.contains("), popout: true, popsOut: true, active: chrome != .hidden, onDelete: close, popOut: popOut, titled: titled)"))
        let detail = try shared("Shared/Documents/DocumentDetailView.swift")
        #expect(detail.contains("if !popout || popsOut {"))
    }

    @Test func thePadDocumentPopoutIsFullScreenAndIOSKeepsConfirmationOutOfOverflow() throws {
        let detail = try shared("Shared/Documents/DocumentDetailView.swift")
        #expect(detail.contains("UIDevice.current.userInterfaceIdiom == .pad"))
        #expect(detail.contains(".fullScreenCover(isPresented: popoutOnPad ? $poppedOut : .constant(false)"))
        #expect(detail.contains(".sheet(isPresented: popoutOnPad ? .constant(false) : $poppedOut"))
        let popout = try shared("Shared/Documents/DocumentPopout.swift")
        #expect(popout.contains("if UIDevice.current.userInterfaceIdiom != .pad"))
        #expect(popout.contains(#"Button("Done") { dismiss() }"#))
        let editor = try shared("Shared/Documents/DocumentRichEditor.swift")
        #expect(editor.contains("ToolbarItem(placement: .confirmationAction) { confirmation }"))
        let buttons = try #require(editor.range(of: "private var confirmation: some View"))
        #expect(editor[buttons.upperBound...].contains(#"Button("Done Editing")"#))
        #expect(!editor[buttons.upperBound...].contains(#"Button("Save")"#))
        #expect(editor[buttons.upperBound...].contains(#"Button("Send Suggestions")"#))
    }

    /// Bug: zoom controls crowded the document actions menu off a narrow iOS toolbar.
    @Test func aNarrowDocumentKeepsItsMenuReachable() throws {
        let detail = try shared("Shared/Documents/DocumentDetailView.swift")
        #expect(detail.contains("private var roomy: Bool { outerWidth >= 700 }"))
        #expect(detail.contains("private var usesZoomMenu: Bool { outerWidth > 0 && !roomy }"))
        #expect(detail.contains([
            "if popout && doc != nil {",
            "#if os(iOS)",
            "if !usesZoomMenu { DocumentZoomControls() }",
            "#else",
            "DocumentZoomControls()",
            "#endif",
        ].joined(separator: "\n            ")))

        let menu = try #require(detail.range(of: "\n        Menu {"))
        let menuBody = detail[menu.upperBound...]
        let label = try #require(menuBody.range(of: "\n        } label: {"))
        #expect(menuBody[..<label.lowerBound].contains([
            "#if os(iOS)",
            "if popout && doc != nil && usesZoomMenu {",
            "    Divider()",
            "    DocumentZoomMenuItems()",
            "}",
            "#endif",
        ].joined(separator: "\n            ")))
    }

    /// Bug: the selected row was the system's accent, with its grey text unreadable on it.
    @Test func aSelectedRowIsNotTheSystemsAccent() throws {
        let source = try shared("Shared/Root/SessionViews.swift")
        #expect(source.contains(".fill(selected ? Color.rowSelected : Color.clear)"))
        #expect(source.contains(".listRowBackground(rowFill(selected: place == .chat && selection == tag))"))
        #expect(source.contains(".listRowBackground(rowFill(selected: place == .meetings))"))
        #expect(source.contains("MeetingsRow(recordingSince: recordingSince, counts: store.meetings, open: meetings)"))
        #expect(source.contains(".listRowBackground(rowFill(selected: place == .reminders))"))
        #expect(source.contains("table.selectionHighlightStyle = .none"))
    }

    /// Bug: opening + or Send's menu morphed the glass it sat in, and the whole composer went with it.
    @Test func theComposersGlassIsBehindItsMenus() throws {
        let source = try shared("Shared/Composer/ComposerView.swift")
        #expect(source.contains("Color.clear.glassSurface(in: RoundedRectangle"))
    }

    /// Bug: the Latest pill was an overlay on the scroll view and covered table cells and footers; then, in the bar, it
    /// raised an opaque band at rest. It keeps its own width; the foot clears behind it only while it shows.
    @Test func latestSitsInTheFade() throws {
        let button = try shared("Shared/Feed/FeedView.swift")
        #expect(!button.contains(".overlay(alignment: .bottom)"))
        let edges = try #require(button.range(of: ".feedEdges(pillVisible: end.pill != nil) {"))
        let pill = try #require(button.range(of: "LatestPillButton(pill: pill)"))
        #expect(edges.lowerBound < pill.lowerBound)
        let start = try #require(button.range(of: "struct LatestPillButton"))
        let body = button[start.lowerBound...]
        let end = try #require(body.range(of: "\n}\n"))
        #expect(!body[..<end.lowerBound].contains(".frame(maxWidth: .infinity)"))
    }

    /// Bug (operator's Mac, 2026-12-11): the pill was copied to the chat screen with `onChange`; SwiftUI skipped the update
    /// that cleared it ("action tried to update multiple times per frame"), and "New below" stayed over the end of the
    /// chat whatever the reader did. It is read where it is drawn, and coming to rest measures the distance again.
    @Test func thePillIsNeverACopyThatCanMissAnUpdate() throws {
        let feed = try shared("Shared/Feed/FeedView.swift")
        #expect(feed.contains("if let pill = end.pill {"))
        #expect(!feed.contains(".onChange(of: pill"))
        #expect(!feed.contains(".onChange(of: end"))
        #expect(feed.contains("case .idle, .decelerating: if end.released(at: Self.distance(context.geometry)) { stickToBottom() }"))
        #expect(feed.contains(".task(id: landings) { await land() }"))
        // At an estimated end nothing is drawn (iPhone Simulator, 2026-12-11): the end alone is not a landing.
        #expect(feed.contains("let atEnd = hear() == .atEnd\n            let there = atEnd && lastDrawn && !pretend"))
        #expect(try !shared("Shared/Chat/ChatScreenModel.swift").contains("var latestPill"))
    }

    @Test func theSettingsAreReachableFromTheChatMenuAndTheTitle() throws {
        let source = try shared("Shared/Chat/ChatScreen.swift")
        let menuStart = try #require(source.range(of: "        Menu {"))
        let earlier = try #require(source.range(of: #"Button { screen.showEarlierChats = true }"#))
        let menu = source[menuStart.lowerBound..<earlier.lowerBound]
        #expect(menu.contains("if !screen.archived {"))
        #expect(menu.contains(#"Label("Settings for \(chat.instance)", systemImage: "gearshape")"#))
        #expect(menu.contains("screen.showInstanceSettings = true"))
        let titleStart = try #require(source.range(of: "struct ChatTitle: View"))
        let title = source[titleStart.lowerBound...]
        #expect(title.contains("ChatTitleDetails(instance: instance, row: row, archived: screen.archived) {\n"
                               + "                    showNote = false\n                    screen.showInstanceSettings = true"))
        let details = try #require(source.range(of: "struct ChatTitleDetails: View"))
        #expect(source[details.lowerBound...].contains(#"Label("Settings for \(instance)", systemImage: "gearshape")"#))
        // The popover once showed "For next cycle" / "No pending notes." to everyone, read as an unexplained control:
        // the notes section appears when notes wait or there is a read or cancellation error.
        #expect(source[details.lowerBound...].contains("if !notes.isEmpty || store.notesRead[instance]?.failure != nil || store.noteActionError[instance] != nil {\n                Divider()\n                PendingNotesView(instance: instance)"))
        #expect(source.contains(".sheet(isPresented: $screen.showInstanceSettings)"))
        #expect(source.contains("|| screen.showInstanceSettings ||"))
        #expect(try shared("Shared/Chat/ChatScreenModel.swift").contains("var showInstanceSettings = false"))
    }

    @Test("Taps on the iPhone's chat title opened Work: its second line was a button 22 pt under it (2026-12-30)")
    func theWholePhoneTitleOpensTheSwitcherAndWorkIsBesideIt() throws {
        let source = try shared("Shared/Chat/ChatScreen.swift")
        let start = try #require(source.range(of: "private func phoneTitle("))
        let end = try #require(source.range(of: "private func status(_ row: InstanceRow)"))
        let title = source[start.upperBound..<end.lowerBound]
        #expect(source.contains("phoneTitle(row, open: switchConversations)"))
        let switcher = try #require(title.range(of: "Button(action: open) {"))
        let hint = try #require(title.range(of: #".accessibilityHint("Choose a conversation")"#))
        let label = title[switcher.upperBound..<hint.lowerBound]
        #expect(label.contains("ConversationLabels.header("), "the state is part of the title's target")
        #expect(label.contains("minHeight: Design.Header.height"))
        #expect(!label.contains("openWork("))
        #expect(title[hint.upperBound...].contains("Button { openWork(instance) } label: {"))
    }

    @Test("The voice picker sheet closed the whole Settings sheet on iPhone (2026-12-02)")
    func settingsSectionsDoNotOwnPresentationOrLoadModifiers() throws {
        // A line scan (a backtracking regex over these files never finished): each `Section` opened on its own line,
        // its closing brace at the same indentation (a `} header: {` / `} footer: {` line goes on), then the modifier
        // chain at that indentation, platform guards skipped. None of them may present or load.
        func offenders(_ source: String) -> [String] {
            let lines = source.components(separatedBy: "\n")
            var found: [String] = []
            for (i, line) in lines.enumerated() {
                let body = line.drop { $0 == " " }
                guard body.hasPrefix("Section"), line.hasSuffix("{") else { continue }
                let indent = String(line.prefix(line.count - body.count))
                var j = i + 1
                while j < lines.count {
                    let other = lines[j]
                    if other.hasPrefix(indent + "}"), !other.hasPrefix(indent + " "), !other.hasSuffix("{") { break }
                    j += 1
                }
                var k = j + 1
                while k < lines.count {
                    let next = lines[k]
                    let trimmed = next.trimmingCharacters(in: .whitespaces)
                    if trimmed.hasPrefix("#") { k += 1; continue }
                    guard next.hasPrefix(indent + "."), !next.hasPrefix(indent + " ") else { break }
                    if [".sheet", ".confirmationDialog", ".alert", ".task"].contains(where: { trimmed.hasPrefix($0) }) {
                        found.append("line \(k + 1): \(trimmed)")
                    }
                    k += 1
                }
            }
            return found
        }
        for path in ["Shared/Settings/InstanceSettingsView.swift", "Shared/Settings/InstanceKeysSection.swift",
                     "Shared/Settings/InstanceLoginSheet.swift",
                     "Shared/Settings/InstanceOrdersSection.swift",
                     "Shared/Settings/InstanceUrgentAlertsSection.swift",
                     "Shared/Settings/ServerSection.swift", "Shared/Settings/ServerKeysSection.swift",
                     "Shared/Settings/SettingsView.swift", "Shared/Settings/AppearancePane.swift"] {
            let source = try shared(path)
            #expect(offenders(source).isEmpty,
                    "Attach presentation and load modifiers to a single row or the Form in \(path): \(offenders(source))")
        }
    }

    @Test("Allow whole mailbox did nothing: a refused access change showed below every label row (2026-12-02)")
    func accessChangeFailuresAreAnAlertNotTheSectionsLastRow() throws {
        let source = try shared("Shared/Settings/InstanceSettingsView.swift")
        // The change path reports through changeError, never the load error printed after every account's rows.
        let setGrants = try #require(source.range(of: "private func setGrants(_ grants: [AccessGrant]"))
        let end = try #require(source.range(of: "\n    }\n", range: setGrants.upperBound..<source.endIndex))
        let body = String(source[setGrants.lowerBound..<end.lowerBound])       // the whole function, however long
        #expect(body.contains("changeError = APIError.from(error)?.message ?? error.localizedDescription"))
        #expect(!body.contains("self.error ="))
        // ...and it is presented on the NavigationStack, where it is on screen wherever the list is scrolled.
        #expect(source.contains(".alert(\"Couldn't change access\", isPresented: Binding("))
        #expect(source.contains("changeError: $accessChangeError,"))
    }

    @Test func theServerSectionIsSharedByBothSettingsScreens() throws {
        for path in ["Shared/Settings/SettingsView.swift", "Shared/Settings/InstanceSettingsView.swift"] {
            let source = try shared(path)
            #expect(source.contains("ServerSection(store: services, restarter:"))
            #expect(source.contains(".modifier(ServiceSettingsControls(store: services, confirming: $confirmingRestart))"))
        }
        let server = try shared("Shared/Settings/ServerSection.swift")
        #expect(server.contains("let store: ServicesStore"))
        #expect(server.contains("These restart a service for all instances."))
        #expect(!server.contains(".stop()"))
    }

    @Test func aRestartAsksFirst() throws {
        let source = try shared("Shared/Settings/ServerSection.swift")
        #expect(source.contains(#"Button("Restart") { confirming = service.name }"#))
        let dialogStart = try #require(source.range(of: ".confirmationDialog(confirmation"))
        let dialogEnd = try #require(source.range(of: "private var confirmation"))
        let dialog = source[dialogStart.lowerBound..<dialogEnd.lowerBound]
        #expect(dialog.contains("Task { await store.restart(name) }"))
        #expect(source.components(separatedBy: "store.restart(").count == 2)
        #expect(source.contains("Restart the API? Running replies would be cut, so it refuses while one runs."))
        #expect(source.contains("Restart the scheduler once its runs end? It starts nothing new until then, and cuts nothing."))
    }

    @Test func textDraftSavesOnFocusLossAndDisappearanceWithoutClearingRefusals() throws {
        let source = try shared("Shared/Settings/InstanceSettingsView.swift")
        #expect(source.contains("@FocusState private var focused: Bool"))
        #expect(source.contains(".onChange(of: focused) { if !focused { submit() } }"))
        #expect(source.contains(".onDisappear(perform: submit)"))
        #expect(source.contains("guard let text = store.drafts[field], text != serverText else { return }"))
        #expect(source.contains("if await store.save(field, value: value), store.drafts[field] == text { store.drafts[field] = nil }"))
        #expect(!source.contains(".onChange(of: serverText) { store.drafts[field] = nil }"))
        #expect(source.contains(".keyboardType(field == .wakeInterval ? .numberPad : field == .cloudCap ? .decimalPad : .default)"))
    }

    @Test func dailyCapPlaceholderDoesNotRepeatItsLabel() throws {
        let source = try shared("Shared/Settings/InstanceSettingsView.swift")
        #expect(source.contains(#"prompt: Text(field == .cloudCap ? "Default""#))
    }

    /// Bug: a Mac settings field repeated "Your name" as a label beside an unmarked blank field.
    @Test func aSettingsFieldHidesItsOwnLabelOnTheMac() throws {
        let source = try shared("Shared/Settings/InstanceSettingsView.swift")
        #expect(source.contains(".labelsHidden()"))
        #expect(source.contains("prompt:"))
    }

    /// Bug: an always-present empty message Section above "Model" made the Mac draw the "Model" header as a row
    /// inside its box, so the popup showed "Model" twice. The message section exists only when there is a message.
    @Test func theModelHeaderIsNotPushedIntoItsBoxByAnEmptySection() throws {
        let source = try shared("Shared/Settings/InstanceSettingsView.swift")
        let ifMessage = try #require(source.range(of: "if let message = store.saveError ?? store.notice {\n                Section {} footer: {"))
        let model = try #require(source.range(of: "} header: {\n            Text(\"Model\")"))
        #expect(ifMessage.upperBound < model.lowerBound)
        #expect(source.components(separatedBy: "Section {} footer:").count == 2)
    }

    @Test func servicesTitleAndPidAvoidAmbiguousServerAndLocalizedNumbers() throws {
        let source = try shared("Shared/Settings/ServerSection.swift")
        #expect(source.contains(#"header: { Text("Services") }"#))
        #expect(source.contains(#"Text("Restarted, new process \(String(pid))")"#))
    }

    @Test func unconfirmedTextDoesNotClaimAMinuteForSchedulerDrains() throws {
        let source = try shared("Shared/Settings/ServerSection.swift")
        #expect(source.contains("Asked, but no new process has appeared yet."))
        #expect(!source.contains("within a minute"))
    }

    @Test func chosenReadingSizePreservesInheritedAccessibilitySize() throws {
        let source = try shared("Shared/Design/Appearance.swift")
        #expect(source.contains(#"@Environment(\.dynamicTypeSize) private var inheritedSize"#))
        #expect(source.contains("if !inheritedSize.isAccessibilitySize, let size ="))
    }

    /// Bug (2026-12-10): a notification tapped on the iPhone, or a button of one, crashed the app. The `async` form of
    /// `didReceive` calls UIKit's handler off the main thread, where UIKit takes the app's snapshot and aborts.
    @Test func theIPhoneAnswersANotificationOnTheMainThread() throws {
        let source = try shared("iOS/SHAFTApp.swift")
        #expect(!source.contains("didReceive response: UNNotificationResponse) async"))
        #expect(source.contains("await MainActor.run { completionHandler() }"))
    }

    /// Bug (2026-12-10): in a LazyVStack an approved card moved to Recent with its buttons and spinner still showing.
    @Test func approvalCardsAreNotLazy() throws {
        let source = try shared("Shared/Approvals/ApprovalsScreen.swift")
        #expect(!source.contains("LazyVStack("))
    }

    @Test func standingOrdersPaneDismissalRefreshOrderAndErrors() throws {
        let settings = try shared("Shared/Settings/InstanceSettingsView.swift")
        #expect(settings.contains(".interactiveDismissDisabled(ordersBusy)"))
        #expect(settings.components(separatedBy: "Button(\"Done\") { dismiss() }.disabled(ordersBusy)").count == 5)
        #expect(settings.contains("NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)"))
        #expect(!settings.contains("ordersStore?.busy != true"))

        let section = try shared("Shared/Settings/InstanceOrdersSection.swift")
        let addHeader = try #require(section.range(of: #"Text("Add")"#))
        let inForceHeader = try #require(section.range(of: #"Text("In force")"#))
        let droppedHeader = try #require(section.range(of: #"Section("Dropped recently")"#))
        #expect(addHeader.lowerBound < inForceHeader.lowerBound)
        #expect(inForceHeader.lowerBound < droppedHeader.lowerBound)
        #expect(section.contains("if store.dropped.isEmpty, let error = store.unlistedRestoreError"))
        #expect(section.contains("if let error = store.unlistedDropError"))
        #expect(section.contains("if let error = store.unlistedRestoreError"))
        // Intro text reads at the top of the pane: Add's footer when loaded, In force's footer while loading/errored.
        let addFooter = try #require(section.range(of: "} footer: {\n                introText"))
        #expect(addFooter.lowerBound < inForceHeader.lowerBound)
        #expect(section.contains("if store.orders == nil {\n                introText"))

        let store = try shared("Shared/Settings/InstanceOrdersStore.swift")
        #expect(store.contains("orders = Array(answer.orders.reversed())"))
        #expect(store.contains("refreshPending = true"))
    }
}
