import Foundation

/// Names one artifact or document for a widget. Its id is the same as the sidebar pin's.
public struct WidgetPageRef: Codable, Hashable, Sendable, Identifiable {
    public enum Target: Codable, Hashable, Sendable {
        case artifact(slug: String)
        case document(path: String)
    }

    public let instance: String
    public let target: Target

    public var id: String {
        switch target {
        case .artifact(let slug): "\(instance)/\(slug)"
        case .document(let path): "\(instance)/doc:\(path)"
        }
    }

    public init?(id: String) {
        let parts = id.split(separator: "/", maxSplits: 1, omittingEmptySubsequences: false)
        guard parts.count == 2, parts[0].range(of: #"\A[a-z][a-z0-9-]{0,30}\z"#, options: .regularExpression) != nil
        else { return nil }
        instance = String(parts[0])
        let target = String(parts[1])
        if target.hasPrefix("doc:") {
            let path = String(target.dropFirst(4))
            guard path.range(of: #"\A[A-Za-z0-9][A-Za-z0-9 _.-]*(/[A-Za-z0-9][A-Za-z0-9 _.-]*){0,3}\.md\z"#,
                             options: .regularExpression) != nil else { return nil }
            self.target = .document(path: path)
        } else {
            guard target.range(of: #"\A[a-z0-9][a-z0-9_-]{0,63}\z"#, options: .regularExpression) != nil else { return nil }
            self.target = .artifact(slug: target)
        }
    }

    init?(instance: String, query: [URLQueryItem]) {
        guard query.count == 1, let value = query[0].value else { return nil }
        switch query[0].name {
        case "slug" where !value.contains(":"): self.init(id: "\(instance)/\(value)")
        case "path": self.init(id: "\(instance)/doc:\(value)")
        default: return nil
        }
    }

    public init(_ pin: SidebarPin) {
        instance = pin.instance
        target = pin.path.map { .document(path: $0) } ?? .artifact(slug: pin.slug)
    }

    public var pin: SidebarPin {
        switch target {
        case .artifact(let slug): SidebarPin(instance: instance, slug: slug, title: slug, version: "")
        case .document(let path): SidebarPin(instance: instance, document: path)
        }
    }

    var query: URLQueryItem {
        switch target {
        case .artifact(let slug): URLQueryItem(name: "slug", value: slug)
        case .document(let path): URLQueryItem(name: "path", value: path)
        }
    }
}

public struct WidgetPage: Codable, Sendable, Equatable {
    public var kind: SidebarPin.Kind
    public var title: String
    public var text: String
    public var items: [String]
    public var doneItems: [String]
    public var open: Int?
    public var done: Int?
    public var updated: Date?
    public var problem: String
    public var reason: String
    public var tickable = false
    public var rev = ""
    /// A tick from the widget was just refused. Set by WidgetLoader, never sent or kept with the page.
    public var tickFailed = false

    public init(kind: SidebarPin.Kind, title: String, text: String, items: [String],
                doneItems: [String] = [], open: Int?, done: Int?, updated: Date?,
                problem: String, reason: String = "") {
        self.kind = kind
        self.title = title
        self.text = text
        self.items = items
        self.doneItems = doneItems
        self.open = open
        self.done = done
        self.updated = updated
        self.problem = problem
        self.reason = reason
    }

    // CamelCase keys match both SHAFTJSON's convertFromSnakeCase (done_items) and WidgetLoader's default JSON coder.
    private enum CodingKeys: String, CodingKey {
        case kind, title, text, items, doneItems, open, done, updated, problem, reason, tickable, rev
    }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        kind = try c.decode(SidebarPin.Kind.self, forKey: .kind)
        title = try c.decode(String.self, forKey: .title)
        text = try c.decode(String.self, forKey: .text)
        items = try c.decode([String].self, forKey: .items)
        doneItems = try c.decodeIfPresent([String].self, forKey: .doneItems) ?? []
        open = try c.decodeIfPresent(Int.self, forKey: .open)
        done = try c.decodeIfPresent(Int.self, forKey: .done)
        updated = try c.decodeIfPresent(Date.self, forKey: .updated)
        problem = try c.decode(String.self, forKey: .problem)
        reason = try c.decodeIfPresent(String.self, forKey: .reason) ?? ""
        tickable = try c.decodeIfPresent(Bool.self, forKey: .tickable) ?? false
        rev = try c.decodeIfPresent(String.self, forKey: .rev) ?? ""
    }
}

public enum WidgetPageFailure: Sendable, Equatable {
    case notReachable
    case outdatedServer
    case couldNotRead
}

public enum WidgetPageContent: Sendable, Equatable {
    case page(WidgetPage, fetchedAt: Date, failure: WidgetPageFailure?)
    case gone
    case notChosen
    case notPaired
    case unavailable(WidgetPageFailure)

    public func canTick(_ text: String, for ref: WidgetPageRef?) -> Bool {
        guard let ref, case .artifact = ref.target,
              case .page(let page, _, failure: nil) = self,
              page.tickable, !page.rev.isEmpty else { return false }
        return page.items.filter { $0 == text }.count == 1 && !page.doneItems.contains(text)
    }

    public func link(for ref: WidgetPageRef?) -> URL? {
        switch self {
        case .gone, .notPaired: nil
        case .page, .notChosen, .unavailable: ref.flatMap { AppLinks.link(to: $0) }
        }
    }
}

extension APIClient {
    public func widgetPage(_ ref: WidgetPageRef) async throws -> WidgetPage {
        guard WidgetPageRef(id: ref.id) == ref else { throw URLError(.badURL) }
        return try await get("/app/v1/widget/\(ref.instance)", query: [ref.query])
    }

    func tickWidgetItem(_ ref: WidgetPageRef, text: String, rev: String) async throws -> WidgetPage {
        guard WidgetPageRef(id: ref.id) == ref, case .artifact(let slug) = ref.target else {
            throw URLError(.badURL)
        }
        return try await post("/app/v1/widget/\(ref.instance)/tick", json: ["slug": slug, "text": text, "rev": rev])
    }
}

extension AppLinks {
    public static func link(to ref: WidgetPageRef) -> URL? {
        guard WidgetPageRef(id: ref.id) == ref else { return nil }
        var parts = URLComponents()
        parts.scheme = "shaft"
        parts.host = "page"
        parts.path = "/\(ref.instance)"
        parts.queryItems = [ref.query]
        return parts.url
    }

    static func pageDestination(in url: URL) -> AppDestination? {
        guard let parts = URLComponents(url: url, resolvingAgainstBaseURL: false),
              parts.user == nil, parts.password == nil, parts.port == nil, parts.fragment == nil,
              parts.percentEncodedPath.hasPrefix("/"),
              let items = parts.queryItems else { return nil }
        let instance = parts.percentEncodedPath.dropFirst()
        guard !instance.contains("/") else { return nil }
        return WidgetPageRef(instance: String(instance), query: items).map { .page($0.pin) }
    }
}
