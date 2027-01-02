import Foundation
import Observation

public enum TabPageContent: Codable, Hashable, Sendable {
    case document(instance: String, path: String)
    case artifact(instance: String, slug: String)
    case meeting(id: String)
    /// A thread of an instance, by its id.
    case chat(instance: String, cid: String)
    /// A section of the sidebar (Calendar, Unread…), by the app's name for it.
    case place(String)

    public var id: String {
        switch self {
        case let .document(instance, path): "\(instance)/doc:\(path)"
        case let .artifact(instance, slug): "\(instance)/\(slug)"
        case let .meeting(id): "meeting:\(id)"
        case let .chat(instance, cid): "\(instance)/chat:\(cid)"
        case let .place(name): "place:\(name)"
        }
    }

    public var instance: String? {
        switch self {
        case let .document(instance, _), let .artifact(instance, _), let .chat(instance, _): instance
        case .meeting, .place: nil
        }
    }

    public var pin: SidebarPin? {
        switch self {
        case let .document(instance, path): SidebarPin(instance: instance, document: path)
        case let .artifact(instance, slug): SidebarPin(instance: instance, slug: slug, title: slug, version: "")
        case .meeting, .chat, .place: nil
        }
    }

    public static func target(_ path: String, instance: String) -> TabPageContent {
        if let slug = ArtifactTarget.slug(of: path) {
            return .artifact(instance: instance, slug: slug)
        }
        return .document(instance: instance, path: path)
    }

    fileprivate var defaultTitle: String {
        switch self {
        case let .document(_, path): (path as NSString).lastPathComponent
        case let .artifact(_, slug): slug
        case .meeting: "Meeting"
        case .chat: "Thread"
        case let .place(name): name.capitalized
        }
    }
}

public struct WorkspaceTab: Codable, Identifiable, Equatable, Sendable {
    public let content: TabPageContent
    public var title: String
    public var pinned: Bool
    public var cid: String?
    public var archived: Bool
    /// Chosen by the operator; nil: the one its kind of page has.
    public var icon: TabIcon? = nil

    public var id: String { content.id }
}

/// The chat is always the first tab. Keeping it outside this list makes it impossible to close or move it.
@MainActor @Observable
public final class WorkspaceTabs {
    public enum Side: String, Codable, Sendable { case leading, trailing }

    public private(set) var tabs: [WorkspaceTab] = []
    public private(set) var selected: String?
    public private(set) var beside: String?
    public private(set) var besideSide: Side = .trailing
    public private(set) var besideFraction: Double = 0.5
    public private(set) var changed: Set<String> = []

    /// One tab as saved: nil when this version cannot read it (a kind added later), so the others still come back.
    private struct SavedTab: Codable {
        let tab: WorkspaceTab?
        init(_ tab: WorkspaceTab) { self.tab = tab }
        init(from decoder: any Decoder) { tab = try? WorkspaceTab(from: decoder) }
        func encode(to encoder: any Encoder) throws { try tab?.encode(to: encoder) }
    }

    private struct Saved: Codable {
        var tabs: [SavedTab]
        var selected: String?
        var beside: String?
        var besideSide: Side
        var besideFraction: Double
        var marks: [String: String]
    }

    private let defaults: UserDefaults
    private let key: String
    @ObservationIgnored private var marks: [String: String] = [:]
    private var closed: [(tab: WorkspaceTab, index: Int)] = []
    @ObservationIgnored private var backgroundOpens: [String] = []

    public init(defaults: UserDefaults = .standard, key: String = "workspace.tabs") {
        self.defaults = defaults
        self.key = key
        guard let data = defaults.data(forKey: key),
              let saved = try? JSONDecoder().decode(Saved.self, from: data) else { return }
        // Migrate saved tabs for the retired Waiting for You and Commitments sections into Work.
        func migrateID(_ id: String) -> String {
            id == "place:waiting" || id == "place:commitments" ? TabPageContent.place("work").id : id
        }
        var ids: Set<String> = []
        let migrated: [WorkspaceTab] = saved.tabs.compactMap(\.tab).map { tab in
            guard case .place(let name) = tab.content, name == "waiting" || name == "commitments" else { return tab }
            return WorkspaceTab(content: .place("work"), title: "Work", pinned: tab.pinned,
                                cid: tab.cid, archived: tab.archived, icon: tab.icon)
        }
        let unique = migrated.filter { ids.insert($0.id).inserted }
        tabs = unique.filter(\.pinned) + unique.filter { !$0.pinned }
        selected = saved.selected.map(migrateID).flatMap { ids.contains($0) ? $0 : nil }
        beside = saved.beside.map(migrateID).flatMap { ids.contains($0) ? $0 : nil }
        besideSide = saved.besideSide
        besideFraction = min(0.75, max(0.25, saved.besideFraction))
        marks = saved.marks.reduce(into: [String: String]()) { result, entry in
            let id = migrateID(entry.key)
            if ids.contains(id) { result[id] = entry.value }
        }
    }

    public var current: WorkspaceTab? { tabs.first { $0.id == selected } }
    public var homeVisible: Bool { selected == nil || selected == beside }
    public var visible: [String] {
        (homeVisible ? beside : selected).map { [$0] } ?? []
    }
    public var canReopen: Bool { reopens != nil }
    /// What `reopen` brings back.
    public var reopens: TabPageContent? { closed.last { index(of: $0.tab.id) == nil }?.tab.content }

    @discardableResult
    public func open(_ content: TabPageContent, title: String? = nil, cid: String? = nil, archived: Bool = false,
                     background: Bool = false) -> String {
        let id = content.id
        if let index = index(of: id) {
            if let title { tabs[index].title = title }
            tabs[index].cid = cid
            tabs[index].archived = archived
        } else {
            // Consecutive background opens follow each other even though the selection stays put.
            let anchor = background ? backgroundOpens.last ?? selected : selected
            let insertion = index(of: anchor).flatMap { tabs[$0].pinned ? nil : $0 + 1 } ?? tabs.count
            let tab = WorkspaceTab(content: content, title: title ?? content.defaultTitle,
                                   pinned: false, cid: cid, archived: archived)
            tabs.insert(tab, at: insertion)
            if background { backgroundOpens.append(id) }
        }
        if !background {
            backgroundOpens.removeAll()
            choose(id)
        }
        save()
        return id
    }

    public func select(_ id: String?) {
        guard id == nil || index(of: id) != nil else { return }
        choose(id)
        save()
    }

    public func select(position: Int) {
        if position == 9 {
            select(tabs.last?.id)
        } else if position == 1 {
            select(nil)
        } else if position > 1, position - 2 < tabs.count {
            select(tabs[position - 2].id)
        }
    }

    public func step(_ by: Int) {
        let count = tabs.count + 1
        let position = (index(of: selected).map { $0 + 1 } ?? 0)
        let next = (position + by % count + count) % count
        select(next == 0 ? nil : tabs[next - 1].id)
    }

    public func close(_ id: String) {
        guard let index = index(of: id) else { return }
        remove(at: index, remember: true)
        save()
    }

    public func closeOthers(keeping id: String) {
        guard index(of: id) != nil else { return }
        for tab in tabs where tab.id != id && !tab.pinned {
            if let index = index(of: tab.id) { remove(at: index, remember: true) }
        }
        save()
    }

    /// A closed tab whose page is no longer there is not one to open again.
    public func forget(_ id: String) {
        closed.removeAll { $0.tab.id == id }
    }

    @discardableResult
    public func reopen() -> String? {
        while let entry = closed.popLast() {
            guard index(of: entry.tab.id) == nil else { continue }
            insert(entry.tab, at: entry.index)
            choose(entry.tab.id)
            save()
            return entry.tab.id
        }
        return nil
    }

    public func move(_ id: String, to index: Int) {
        guard let source = self.index(of: id) else { return }
        let tab = tabs.remove(at: source)
        insert(tab, at: index)
        save()
    }

    public func setPinned(_ id: String, _ pinned: Bool) {
        guard let index = index(of: id), tabs[index].pinned != pinned else { return }
        var tab = tabs.remove(at: index)
        tab.pinned = pinned
        insert(tab, at: pinnedCount)
        save()
    }

    public func split(_ id: String, side: Side) {
        guard index(of: id) != nil else { return }
        beside = id
        besideSide = side
        choose(id)
        save()
    }

    public func unsplit() {
        beside = nil
        choose(nil)
        save()
    }

    public func resizeSplit(_ fraction: Double) {
        guard !fraction.isNaN else { return }
        besideFraction = min(0.75, max(0.25, fraction))
        save()
    }

    public func setTitle(_ id: String, _ title: String) {
        guard let index = index(of: id), tabs[index].title != title else { return }
        tabs[index].title = title
        save()
    }

    public func setIcon(_ id: String, _ icon: TabIcon?) {
        guard let index = index(of: id), tabs[index].icon != icon else { return }
        tabs[index].icon = icon
        save()
    }

    public func noteSeen(_ id: String, mark: String?) {
        guard index(of: id) != nil else { return }
        marks[id] = mark
        changed.remove(id)
        save()
    }

    public func noteListed(_ marks: [String: String]) {
        let visible = Set(visible)
        for tab in tabs {
            let id = tab.id
            guard let mark = marks[id] else { continue }
            if visible.contains(id) || self.marks[id] == nil {
                self.marks[id] = mark
                changed.remove(id)
            } else if self.marks[id] != mark {
                changed.insert(id)
            } else {
                changed.remove(id)
            }
        }
        save()
    }

    /// Another server's: nothing of these tabs is there.
    public func removeAll() {
        tabs = []
        closed = []
        marks = [:]
        changed = []
        beside = nil
        choose(nil)
        save()
    }

    public func keepInstances(_ names: Set<String>) {
        for tab in tabs {
            if let instance = tab.content.instance, !names.contains(instance), let index = index(of: tab.id) {
                remove(at: index, remember: false)
            }
        }
        closed.removeAll { entry in
            entry.tab.content.instance.map { !names.contains($0) } ?? false
        }
        save()
    }

    private func index(of id: String?) -> Int? {
        tabs.firstIndex { $0.id == id }
    }

    private var pinnedCount: Int { tabs.prefix(while: \.pinned).count }

    private func insert(_ tab: WorkspaceTab, at index: Int) {
        let lower = tab.pinned ? 0 : pinnedCount
        let upper = tab.pinned ? pinnedCount : tabs.count
        tabs.insert(tab, at: min(upper, max(lower, index)))
    }

    private func choose(_ id: String?) {
        if selected != id { backgroundOpens.removeAll() }
        selected = id
        changed.subtract(visible)
    }

    private func remove(at index: Int, remember: Bool) {
        let tab = tabs.remove(at: index)
        if remember {
            closed.append((tab, index))
            if closed.count > 20 { closed.removeFirst() }
        }
        let id = tab.id
        marks.removeValue(forKey: id)
        changed.remove(id)
        backgroundOpens.removeAll { $0 == id }
        let wasBeside = beside == id
        if wasBeside { beside = nil }
        if selected == id {
            choose(wasBeside || tabs.isEmpty ? nil : tabs[min(index, tabs.count - 1)].id)
        }
    }

    /// Keep a single snapshot so a relaunch cannot restore a selection from a different tab list.
    private func save() {
        let saved = Saved(tabs: tabs.map(SavedTab.init), selected: selected, beside: beside, besideSide: besideSide,
                          besideFraction: besideFraction, marks: marks)
        let encoder = JSONEncoder()
        encoder.outputFormatting = .sortedKeys
        guard let data = try? encoder.encode(saved), data != defaults.data(forKey: key) else { return }
        defaults.set(data, forKey: key)
    }
}
