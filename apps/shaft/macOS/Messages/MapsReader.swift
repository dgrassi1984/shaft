import CoreFoundation
import Foundation
import MapKit

/// The `maps-…` operations of SHAFT's headless MessagesReader, using Apple Maps without opening a window.
enum MapsReader {
    static let protocolVersion = 1
    static let requestTimeout: TimeInterval = 20
    static let answerTimeout: TimeInterval = 45
    typealias Failure = MessagesReader.Failure
    typealias Coordinate = CLLocationCoordinate2D

    static func handles(_ operation: String) -> Bool { operation.hasPrefix("maps-") }

    static func answer(_ operation: String, _ request: [String: Any]) throws -> [String: Any] {
        try Request(operation, request).run()
    }

    // MARK: Requests

    struct Journey {
        let points: [Coordinate]
        let mode: MKDirectionsTransportType
        let depart: Date?
    }

    enum Request {
        case search(query: String, center: Coordinate?, span: Double, limit: Int)
        case place(MKMapItem.Identifier)
        case route(Journey, alternatives: Bool)
        case along(points: [Coordinate], query: String, within: Double, limit: Int)
        case detours(Journey, places: [Coordinate])

        init(_ operation: String, _ request: [String: Any]) throws {
            func text(_ key: String) throws -> String {
                guard let value = request[key] as? String, !value.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                else { throw bad(key) }
                return value
            }
            func positive(_ key: String) throws -> Double {
                guard let value = number(request[key]), value > 0 else { throw bad(key) }
                return value
            }
            func limit() throws -> Int {
                let value = try positive("limit")
                guard let count = Int(exactly: value) else { throw bad("limit") }
                return count
            }
            func coordinates(_ key: String) throws -> [Coordinate] {
                guard let values = request[key] as? [Any] else { throw bad(key) }
                return try values.map { try coordinate($0, key: key) }
            }
            func journey() throws -> Journey {
                let mode: MKDirectionsTransportType
                switch try text("mode") {
                case "car": mode = .automobile
                case "walk": mode = .walking
                case "bike": mode = .cycling
                case "transit": mode = .transit
                default: throw bad("mode")
                }
                var depart: Date?
                if !(request["depart"] is NSNull) {
                    let value = try text("depart")
                    let parser = ISO8601DateFormatter()
                    depart = parser.date(from: value)
                    if depart == nil {
                        parser.formatOptions.insert(.withFractionalSeconds)
                        depart = parser.date(from: value)
                    }
                    guard depart != nil else { throw bad("depart") }
                }
                let from = try coordinate(request["from"], key: "from")
                let to = try coordinate(request["to"], key: "to")
                return Journey(points: [from] + (try coordinates("via")) + [to], mode: mode, depart: depart)
            }
            switch operation {
            case "maps-search":
                let center = request["center"] is NSNull ? nil : try coordinate(request["center"], key: "center")
                self = .search(query: try text("query"), center: center, span: try positive("span_m"), limit: try limit())
            case "maps-place":
                guard let id = MKMapItem.Identifier(rawValue: try text("id")) else { throw bad("id") }
                self = .place(id)
            case "maps-route":
                guard let flag = request["alternatives"] as? NSNumber, CFGetTypeID(flag) == CFBooleanGetTypeID()
                else { throw bad("alternatives") }
                self = .route(try journey(), alternatives: flag.boolValue)
            case "maps-along":
                self = .along(points: try decode(text("points")), query: try text("query"),
                              within: try positive("within_m"), limit: try limit())
            case "maps-detours":
                let places = try coordinates("places")
                guard places.count <= 5 else { throw bad("places") }
                self = .detours(try journey(), places: places)
            default: throw bad("operation")
            }
        }

        func run() throws -> [String: Any] {
            switch self {
            case .search(let query, let center, let span, let limit):
                return ["places": try MapsReader.search(query, center: center, span: span).wait().prefix(limit).map(describe)]
            case .place(let id):
                let request = MKMapItemRequest(mapItemIdentifier: id)
                let item = try Pending<MKMapItem>(cancel: request.cancel, start: request.getMapItem).wait()
                return ["place": describe(item)]
            case .route(let journey, let alternatives):
                return ["roads": try roads(journey, alternatives: alternatives).map { $0.json }]
            case .along(let points, let query, let within, let limit):
                return ["places": try MapsReader.along(points, query: query, within: within, limit: limit)]
            case .detours(let journey, let places): return try MapsReader.detours(journey, places: places)
            }
        }
    }

    private static func bad(_ field: String) -> Failure { Failure(code: "bad-request", message: "invalid " + field) }

    private static func number(_ raw: Any?) -> Double? {
        guard let value = raw as? NSNumber, CFGetTypeID(value) != CFBooleanGetTypeID(), value.doubleValue.isFinite
        else { return nil }
        return value.doubleValue
    }

    private static func coordinate(_ raw: Any?, key: String) throws -> Coordinate {
        guard let values = raw as? [Any], values.count == 2, let lat = number(values[0]), let lon = number(values[1])
        else { throw bad(key) }
        let point = Coordinate(latitude: lat, longitude: lon)
        guard CLLocationCoordinate2DIsValid(point) else { throw bad(key) }
        return point
    }

    private static func pair(_ point: Coordinate) -> [Double] { [point.latitude, point.longitude] }

    // MARK: MapKit requests

    /// MapKit completes on the main queue. Pump its run loop while the reader is answering a line of input.
    /// A late callback owns only its own result, never a later request's result.
    private final class Pending<Value>: @unchecked Sendable {
        // Both the waiter and MapKit callbacks run on the main thread.
        private var result: Result<Value, Failure>?
        private let deadline: TimeInterval
        private let cancel: () -> Void

        init(cancel: @escaping () -> Void, until: TimeInterval = .infinity,
             start: (@escaping @Sendable (Value?, (any Error)?) -> Void) -> Void) throws {
            precondition(Thread.isMainThread)
            self.cancel = cancel
            deadline = min(until, ProcessInfo.processInfo.systemUptime + requestTimeout)
            guard ProcessInfo.processInfo.systemUptime < deadline else {
                throw Failure(code: "failed", message: "Maps did not answer in time")
            }
            start { [weak self] value, error in
                precondition(Thread.isMainThread)
                guard let self, ProcessInfo.processInfo.systemUptime < self.deadline else { return }
                if let error { self.result = .failure(failure(error)) }
                else if let value { self.result = .success(value) }
                else { self.result = .failure(Failure(code: "not-found", message: "Maps found nothing")) }
            }
        }

        func wait() throws -> Value {
            precondition(Thread.isMainThread)
            while result == nil {
                let remaining = deadline - ProcessInfo.processInfo.systemUptime
                guard remaining > 0 else { break }
                _ = RunLoop.main.run(mode: .default, before: Date(timeIntervalSinceNow: min(0.05, remaining)))
            }
            guard let result else {
                cancel()
                throw Failure(code: "failed", message: "Maps did not answer in time")
            }
            return try result.get()
        }
    }

    static func failure(_ error: any Error) -> Failure {
        var next: NSError? = error as NSError
        while let now = next {
            if now.domain == MKError.errorDomain {
                switch UInt(exactly: now.code).flatMap(MKError.Code.init(rawValue:)) {
                case .loadingThrottled: return Failure(code: "throttled", message: "Maps is limiting requests")
                case .placemarkNotFound, .directionsNotFound: return Failure(code: "not-found", message: "Maps found nothing")
                default: break
                }
            }
            if now.domain == NSURLErrorDomain,
               [NSURLErrorNotConnectedToInternet, NSURLErrorNetworkConnectionLost, NSURLErrorCannotConnectToHost,
                NSURLErrorCannotFindHost, NSURLErrorDNSLookupFailed].contains(now.code) {
                return Failure(code: "offline", message: "Maps cannot reach the network")
            }
            next = now.userInfo[NSUnderlyingErrorKey] as? NSError
        }
        return Failure(code: "failed", message: "Maps could not answer")
    }

    private static func search(_ query: String, center: Coordinate?, span: Double,
                               until: TimeInterval = .infinity) throws -> Pending<[MKMapItem]> {
        let request = MKLocalSearch.Request()
        request.naturalLanguageQuery = query
        if let center {
            request.region = MKCoordinateRegion(center: center, latitudinalMeters: min(span, 40_000_000), longitudinalMeters: min(span, 40_000_000))
            request.regionPriority = .required
        }
        let search = MKLocalSearch(request: request)
        return try Pending(cancel: search.cancel, until: until) { done in
            search.start { response, error in
                if let error, failure(error).code == "not-found" { done([], nil) }
                else { done(response?.mapItems, error) }
            }
        }
    }

    private static func describe(_ item: MKMapItem) -> [String: Any] {
        let point = item.location.coordinate
        return ["id": item.identifier?.rawValue ?? NSNull(), "name": item.name ?? "",
                "address": item.address?.fullAddress ?? "", "lat": point.latitude, "lon": point.longitude,
                "phone": item.phoneNumber ?? NSNull(), "url": item.url?.absoluteString ?? NSNull()]
    }

    // MARK: Roads

    struct Road {
        var name: String
        var distance: Double
        var duration: Double
        var tolls: Bool
        var notices: [String]
        var points: [Coordinate]?
        var hint: Coordinate?

        var json: [String: Any] {
            ["name": name, "distance_m": distance, "duration_s": duration, "tolls": tolls, "notices": notices,
             "points": points.map { encode(simplify($0)) } ?? NSNull(), "via_hint": hint.map(pair) ?? NSNull()]
        }
    }

    private static func directions(_ from: Coordinate, _ to: Coordinate, mode: MKDirectionsTransportType,
                                   depart: Date?, alternatives: Bool = false, until: TimeInterval = .infinity) throws -> [Road] {
        guard ProcessInfo.processInfo.systemUptime < until else {
            throw Failure(code: "failed", message: "Maps did not answer in time")
        }
        func item(_ point: Coordinate) -> MKMapItem {
            MKMapItem(location: CLLocation(latitude: point.latitude, longitude: point.longitude), address: nil)
        }
        let request = MKDirections.Request()
        request.source = item(from)
        request.destination = item(to)
        request.transportType = mode
        request.departureDate = depart
        request.requestsAlternateRoutes = alternatives && mode != .transit
        let directions = MKDirections(request: request)
        if mode == .transit {
            let eta = try Pending<MKDirections.ETAResponse>(cancel: directions.cancel, until: until, start: directions.calculateETA).wait()
            return [Road(name: "Transit", distance: eta.distance, duration: eta.expectedTravelTime,
                         tolls: false, notices: [], points: nil)]
        }
        let found = try Pending<MKDirections.Response>(cancel: directions.cancel, until: until, start: directions.calculate).wait()
        guard !found.routes.isEmpty else { throw Failure(code: "not-found", message: "Maps found no road") }
        return found.routes.map { route in
            let line = route.polyline
            var points = [Coordinate](repeating: from, count: line.pointCount)
            line.getCoordinates(&points, range: NSRange(location: 0, length: points.count))
            return Road(name: route.name, distance: route.distance, duration: route.expectedTravelTime,
                        tolls: route.hasTolls, notices: route.advisoryNotices, points: points)
        }
    }

    private static func legs(_ journey: Journey, until: TimeInterval = .infinity) throws -> [Road] {
        var elapsed = 0.0, roads: [Road] = []
        let depart = journey.depart ?? Date()
        for (from, to) in zip(journey.points, journey.points.dropFirst()) {
            let leg = try directions(from, to, mode: journey.mode, depart: depart.addingTimeInterval(elapsed), until: until)[0]
            roads.append(leg)
            elapsed += leg.duration
        }
        return roads
    }

    private static func roads(_ journey: Journey, alternatives: Bool) throws -> [Road] {
        if journey.points.count == 2 {
            let found = try directions(journey.points[0], journey.points[1], mode: journey.mode,
                                       depart: journey.depart, alternatives: alternatives)
            return alternatives ? distinguish(found) : Array(found.prefix(1))
        }
        let found = try legs(journey)
        var joined = found[0]
        for leg in found.dropFirst() {
            if !joined.name.contains(leg.name) { joined.name += " / " + leg.name }
            joined.distance += leg.distance
            joined.duration += leg.duration
            joined.tolls = joined.tolls || leg.tolls
            for notice in leg.notices where !joined.notices.contains(notice) { joined.notices.append(notice) }
            if let points = leg.points {
                if let last = joined.points?.last, let first = points.first, pair(last) == pair(first) {
                    joined.points?.append(contentsOf: points.dropFirst())
                } else {
                    joined.points?.append(contentsOf: points)
                }
            }
        }
        return [joined]
    }

    static func distinguish(_ roads: [Road]) -> [Road] {
        var found = roads
        let names = Dictionary(grouping: found, by: \.name)
        var used = Set<String>()
        for i in found.indices {
            if names[found[i].name, default: []].count > 1 {
                found[i].name += String(format: " (%.1f km)", found[i].distance / 1000)
            }
            let name = found[i].name
            var suffix = 2
            while !used.insert(found[i].name).inserted {
                found[i].name = "\(name) (\(suffix))"
                suffix += 1
            }
            if found.count > 1, let points = found[i].points {
                found[i].hint = distinctHint(points, others: found.indices.filter { $0 != i }.compactMap { found[$0].points })
            }
        }
        return found
    }

    // MARK: Polyline, precision 5

    static func encode(_ points: [Coordinate]) -> String {
        var bytes: [UInt8] = [], lat = 0, lon = 0
        func append(_ delta: Int) {
            var value = delta < 0 ? ~(delta << 1) : delta << 1
            while value >= 32 {
                bytes.append(UInt8((value & 31) | 32) + 63)
                value >>= 5
            }
            bytes.append(UInt8(value) + 63)
        }
        for point in points {
            let y = Int((point.latitude * 100_000).rounded()), x = Int((point.longitude * 100_000).rounded())
            append(y - lat)
            append(x - lon)
            (lat, lon) = (y, x)
        }
        return String(decoding: bytes, as: UTF8.self)
    }

    static func decode(_ text: String) throws -> [Coordinate] {
        var bytes = text.utf8.makeIterator(), points: [Coordinate] = [], lat = 0, lon = 0
        func delta(_ first: UInt8) throws -> Int {
            var byte = first, value = 0
            for shift in stride(from: 0, through: 25, by: 5) {
                guard (63 ... 126).contains(byte) else { throw bad("points") }
                let chunk = Int(byte) - 63
                value |= (chunk & 31) << shift
                if chunk < 32 { return value & 1 == 0 ? value >> 1 : ~(value >> 1) }
                guard let next = bytes.next() else { throw bad("points") }
                byte = next
            }
            throw bad("points")
        }
        while let first = bytes.next() {
            lat += try delta(first)
            guard let second = bytes.next() else { throw bad("points") }
            lon += try delta(second)
            points.append(try coordinate([Double(lat) / 100_000, Double(lon) / 100_000], key: "points"))
        }
        guard points.count >= 2 else { throw bad("points") }
        return points
    }

    // MARK: Geometry

    /// Iterative Douglas-Peucker. Project once and measure in local metres at each point.
    static func simplify(_ points: [Coordinate]) -> [Coordinate] {
        guard points.count > 2 else { return points }
        let world = MKMapSize.world.width
        var projected: [(x: Double, y: Double, scale: Double)] = []
        projected.reserveCapacity(points.count)
        for point in points {
            let map = MKMapPoint(point)
            var x = map.x
            if let last = projected.last {
                x -= world * ((x - last.x) / world).rounded()
            }
            let scale = MKMetersPerMapPointAtLatitude(point.latitude)
            projected.append((x, map.y, scale * scale))
        }
        var keep = [Bool](repeating: false, count: points.count)
        keep[0] = true
        keep[points.count - 1] = true
        var pending = [(0, points.count - 1)]
        while let (first, last) = pending.popLast() {
            let a = projected[first], b = projected[last]
            let dx = b.x - a.x, dy = b.y - a.y
            let squared = dx * dx + dy * dy
            var farthest = first, maximum = 100.0  // 10 metres squared
            for i in (first + 1) ..< last {
                let p = projected[i]
                let x = p.x - a.x, y = p.y - a.y
                let fraction = squared == 0 ? 0 : min(1, max(0, (x * dx + y * dy) / squared))
                let offX = x - fraction * dx, offY = y - fraction * dy
                let off = (offX * offX + offY * offY) * p.scale
                if off > maximum {
                    maximum = off
                    farthest = i
                }
            }
            if farthest != first {
                keep[farthest] = true
                pending.append((first, farthest))
                pending.append((farthest, last))
            }
        }
        return points.indices.compactMap { keep[$0] ? points[$0] : nil }
    }

    struct Position {
        let off: Double
        let along: Double
    }

    /// Work in local map points, wrapping the x-axis at the date line. Distances are in metres.
    private static func segment(_ a: Coordinate, _ b: Coordinate, nearest point: Coordinate) -> (fraction: Double, off: Double) {
        let start = MKMapPoint(a), end = MKMapPoint(b), target = MKMapPoint(point)
        let world = MKMapSize.world.width
        func wrap(_ x: Double) -> Double { x - world * (x / world).rounded() }
        let dx = wrap(end.x - start.x), dy = end.y - start.y
        let x = wrap(target.x - start.x), y = target.y - start.y
        let squared = dx * dx + dy * dy
        let fraction = squared == 0 ? 0 : min(1, max(0, (x * dx + y * dy) / squared))
        let nearest = interpolate(a, b, fraction: fraction)
        return (fraction, distance(nearest, point))
    }

    private static func distance(_ a: Coordinate, _ b: Coordinate) -> Double {
        CLLocation(latitude: a.latitude, longitude: a.longitude).distance(from: CLLocation(latitude: b.latitude, longitude: b.longitude))
    }

    private static func interpolate(_ a: Coordinate, _ b: Coordinate, fraction: Double) -> Coordinate {
        let start = MKMapPoint(a), end = MKMapPoint(b), world = MKMapSize.world.width
        let dx = end.x - start.x
        let x = start.x + (dx - world * (dx / world).rounded()) * fraction
        let wrapped = (x + world).truncatingRemainder(dividingBy: world)
        return MKMapPoint(x: wrapped, y: start.y + (end.y - start.y) * fraction).coordinate
    }

    static func position(_ point: Coordinate, on points: [Coordinate]) -> Position {
        guard let first = points.first else { return Position(off: .infinity, along: 0) }
        var best = Position(off: distance(point, first), along: 0), elapsed = 0.0
        for (a, b) in zip(points, points.dropFirst()) {
            let length = distance(a, b), projection = segment(a, b, nearest: point)
            if projection.off < best.off { best = Position(off: projection.off, along: elapsed + length * projection.fraction) }
            elapsed += length
        }
        return best
    }

    static func distinctHint(_ points: [Coordinate], others: [[Coordinate]]) -> Coordinate? {
        guard !others.isEmpty else { return nil }
        var best: Coordinate?, clearance = 300.0
        // A long road has thousands of points, each measured against every other road: some 150 tell them apart.
        for point in stride(from: 0, to: points.count, by: max(1, points.count / 150)).map({ points[$0] }) {
            let off = others.map { position(point, on: $0).off }.min() ?? 0
            if off > clearance { best = point; clearance = off }
        }
        return best
    }

    struct Sample {
        let point: Coordinate
        let along: Double
        let span: Double
    }

    static func samples(_ points: [Coordinate], within: Double) -> [Sample] {
        guard let first = points.first else { return [] }
        let lengths = zip(points, points.dropFirst()).map(distance)
        let total = lengths.reduce(0, +)
        let count = max(1, Int(min(12, ceil(total / 8_000))))
        let gap = total / Double(count)
        var index = 0, start = 0.0
        return (0 ..< count).map { i in
            let along = (Double(i) + 0.5) * gap
            while index < lengths.count - 1, start + lengths[index] < along {
                start += lengths[index]
                index += 1
            }
            let point: Coordinate
            if lengths.isEmpty { point = first }
            else if lengths[index] == 0 { point = points[index] }
            else { point = interpolate(points[index], points[index + 1], fraction: (along - start) / lengths[index]) }
            return Sample(point: point, along: along, span: gap + 2 * within)
        }
    }

    struct Candidate {
        let place: [String: Any]
        let position: Position
    }

    static func mix(_ candidates: [Candidate], samples: [Sample], limit: Int) -> [Candidate] {
        guard !samples.isEmpty, limit > 0 else { return [] }
        var buckets = [[Candidate]](repeating: [], count: samples.count)
        var seen = Set<String>()
        for candidate in candidates.sorted(by: { $0.position.off < $1.position.off }) {
            if let id = candidate.place["id"] as? String, !seen.insert(id).inserted { continue }
            let index = samples.indices.min { abs(samples[$0].along - candidate.position.along) < abs(samples[$1].along - candidate.position.along) }!
            buckets[index].append(candidate)
        }
        let cap = (limit - 1) / samples.count + 1
        let perSample = cap < limit ? cap + 1 : cap
        var chosen: [Candidate] = []
        for rank in 0 ..< min(perSample, buckets.map(\.count).max() ?? 0) {
            let round = buckets.compactMap { rank < $0.count ? $0[rank] : nil }
            let remaining = limit - chosen.count
            if round.count <= remaining {
                chosen.append(contentsOf: round)
            } else {
                // Spread a partial round across the occupied samples, taking the closest place in each group.
                for i in 0 ..< remaining {
                    let group = round[i * round.count / remaining ..< (i + 1) * round.count / remaining]
                    if let best = group.min(by: { $0.position.off < $1.position.off }) { chosen.append(best) }
                }
            }
            if chosen.count == limit { break }
        }
        return chosen.sorted { $0.position.along < $1.position.along }
    }

    static func along(_ points: [Coordinate], query: String, within: Double, limit: Int,
                      until: TimeInterval = ProcessInfo.processInfo.systemUptime + answerTimeout,
                      now: () -> TimeInterval = { ProcessInfo.processInfo.systemUptime },
                      startSearch: ((Sample) throws -> () throws -> [MKMapItem])? = nil) throws -> [[String: Any]] {
        let samples = samples(points, within: within)
        var candidates: [Candidate] = []
        var firstFailure: (any Error)?
        var succeeded = false
        for start in stride(from: 0, to: samples.count, by: 4) {
            guard now() < until else { break }
            let pending = samples[start ..< min(start + 4, samples.count)].map { sample in
                Result<() throws -> [MKMapItem], any Error> {
                    guard now() < until else {
                        throw Failure(code: "failed", message: "Maps did not answer in time")
                    }
                    if let startSearch { return try startSearch(sample) }
                    let request = try search(query, center: sample.point, span: sample.span, until: until)
                    return { try request.wait() }
                }
            }
            // Collect the entire batch, even when one fails, before another request can be started.
            let results = pending.map { request in Result { try request.get()() } }
            for result in results {
                switch result {
                case .failure(let error):
                    if firstFailure == nil { firstFailure = error }
                case .success(let items):
                    succeeded = true
                    for item in items {
                        let found = position(item.location.coordinate, on: points)
                        if found.off <= within { candidates.append(Candidate(place: describe(item), position: found)) }
                    }
                }
            }
        }
        if !succeeded {
            throw firstFailure ?? Failure(code: "failed", message: "Maps did not answer in time")
        }
        return mix(candidates, samples: samples, limit: limit).map { candidate in
            var place = candidate.place
            place["off_m"] = candidate.position.off
            place["along_m"] = candidate.position.along
            return place
        }
    }

    // MARK: Detours

    static func detour(base: Double, before: Double, toStop: Double, after: Double) -> [String: Double] {
        ["detour_s": max(0, before + toStop + after - base), "arrive_s": before + toStop]
    }

    static func insertion(_ place: Coordinate, legs: [[Coordinate]]) -> Int {
        legs.indices.min { position(place, on: legs[$0]).off < position(place, on: legs[$1]).off } ?? 0
    }

    static func detours(_ journey: Journey, places: [Coordinate],
                        until: TimeInterval = ProcessInfo.processInfo.systemUptime + answerTimeout) throws -> [String: Any] {
        let depart = journey.depart ?? Date()
        let base: [Road]
        do {
            base = try legs(Journey(points: journey.points, mode: journey.mode, depart: depart), until: until)
        } catch {
            if ProcessInfo.processInfo.systemUptime >= until {
                return ["base_s": NSNull(), "stops": places.map { _ in NSNull() }]
            }
            throw error
        }
        let duration = base.reduce(0) { $0 + $1.duration }
        let lines = base.indices.map { base[$0].points ?? [journey.points[$0], journey.points[$0 + 1]] }
        let stops: [Any] = places.map { place in
            guard ProcessInfo.processInfo.systemUptime < until else { return NSNull() }
            let index = insertion(place, legs: lines)
            let before = base.prefix(index).reduce(0) { $0 + $1.duration }
            do {
                let toStop = try directions(journey.points[index], place, mode: journey.mode,
                                            depart: depart.addingTimeInterval(before), until: until)[0].duration
                let remaining = Journey(points: [place] + Array(journey.points.dropFirst(index + 1)), mode: journey.mode,
                                        depart: depart.addingTimeInterval(before + toStop))
                let after = try legs(remaining, until: until).reduce(0) { $0 + $1.duration }
                return detour(base: duration, before: before, toStop: toStop, after: after)
            } catch { return NSNull() }
        }
        return ["base_s": duration, "stops": stops]
    }
}
