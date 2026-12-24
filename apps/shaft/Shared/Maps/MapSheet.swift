import MapKit
import SHAFTKit
import SwiftUI

/// The geometry is temporary, and shared by the snapshot and the live sheet.
@MainActor
struct MapGeometry {
    struct Pin {
        let index: Int
        let coordinate: CLLocationCoordinate2D
    }

    struct Endpoint {
        let name: String
        let coordinate: CLLocationCoordinate2D
    }

    var roads: [[CLLocationCoordinate2D]]
    var pins: [Pin]
    var ends: [Endpoint]

    var region: MKCoordinateRegion? {
        let coordinates = roads.flatMap { $0 } + pins.map(\.coordinate) + ends.map(\.coordinate)
        guard let first = coordinates.first else { return nil }
        let latitudes = coordinates.map(\.latitude)
        let longitudes = coordinates.map(\.longitude)
        let south = latitudes.min() ?? first.latitude
        let north = latitudes.max() ?? first.latitude
        let west = longitudes.min() ?? first.longitude
        let east = longitudes.max() ?? first.longitude
        return MKCoordinateRegion(center: .init(latitude: (north + south) / 2, longitude: (east + west) / 2),
                                  span: .init(latitudeDelta: min(180, max(0.01, (north - south) * 1.4)),
                                              longitudeDelta: min(360, max(0.01, (east - west) * 1.4))))
    }

    static func placeItem(_ place: ChatMap.Place, expired: Bool = false) async throws -> MKMapItem? {
        if let id = place.id, let identifier = MKMapItem.Identifier(rawValue: id) {
            return try await MKMapItemRequest(mapItemIdentifier: identifier).mapItem
        }
        guard !expired, let coordinate = place.coordinate else { return nil }
        let item = MKMapItem(location: CLLocation(latitude: coordinate.latitude, longitude: coordinate.longitude), address: nil)
        item.name = place.name
        return item
    }

    private static func coordinate(_ place: ChatMap.Place?, expired: Bool) async -> CLLocationCoordinate2D? {
        guard !Task.isCancelled, let place else { return nil }
        if !expired, let coordinate = place.coordinate { return coordinate.location }
        guard place.id != nil else { return nil }
        return (try? await placeItem(place, expired: expired))?.location.coordinate
    }

    static func load(_ map: ChatMap) async -> MapGeometry {
        let expired = map.isExpired
        var pins: [Pin] = []
        for (index, stop) in map.stops.enumerated() {
            if Task.isCancelled { break }
            if let coordinate = await coordinate(stop.place, expired: expired) {
                pins.append(Pin(index: index, coordinate: coordinate))
            }
        }
        let start = await coordinate(map.start, expired: expired)
        let end = await coordinate(map.end, expired: expired)
        var roads = expired ? [] : map.roads.map { $0.points.map(Polyline.decode)?.map(\.location) ?? [] }
        // Expired routes have no line. Route anew using the surviving place IDs and vias.
        if roads.isEmpty, let start, let end, !Task.isCancelled {
            let coordinates = [start] + map.via.map(\.location) + [end]
            var line: [CLLocationCoordinate2D] = []
            for (from, to) in zip(coordinates, coordinates.dropFirst()) {
                let request = MKDirections.Request()
                request.source = MKMapItem(location: CLLocation(latitude: from.latitude, longitude: from.longitude), address: nil)
                request.destination = MKMapItem(location: CLLocation(latitude: to.latitude, longitude: to.longitude), address: nil)
                switch map.mode {
                case "walk": request.transportType = .walking
                case "bike": request.transportType = .cycling
                case "transit": request.transportType = .transit
                default: request.transportType = .automobile
                }
                guard !Task.isCancelled, let route = try? await MKDirections(request: request).calculate().routes.first else {
                    line = []
                    break
                }
                var points = Array(repeating: CLLocationCoordinate2D(), count: route.polyline.pointCount)
                route.polyline.getCoordinates(&points, range: NSRange(location: 0, length: points.count))
                line += points
            }
            if !line.isEmpty { roads = [line] }
        }
        let ends = [start.map { Endpoint(name: map.start?.name ?? "Start", coordinate: $0) },
                    end.map { Endpoint(name: map.end?.name ?? "Destination", coordinate: $0) }].compactMap { $0 }
        return MapGeometry(roads: roads, pins: pins, ends: ends)
    }
}

private extension MapCoordinate {
    var location: CLLocationCoordinate2D { .init(latitude: latitude, longitude: longitude) }
}

struct MapNumber: View {
    let index: Int
    var selected = true

    var body: some View {
        Text("\(index + 1)")
            .font(Design.Text.pill)
            .foregroundStyle(Color.onAccent)
            .padding(Design.Space.s4)
            .frame(minWidth: Design.Space.s24, minHeight: Design.Space.s24)
            .background(selected ? Color.brand : Color.textSecondary, in: Circle())
            .accessibilityHidden(true)
    }
}

struct MapSheet: View {
    let map: ChatMap
    let initialGeometry: MapGeometry?
    let road: Int
    let stops: Set<Int>
    @State private var loaded: MapGeometry?
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            Group {
                if let geometry = initialGeometry ?? loaded, let region = geometry.region {
                    Map(initialPosition: .region(region)) {
                        ForEach(geometry.roads.indices.sorted(by: { ($0 == road ? 1 : 0) < ($1 == road ? 1 : 0) }), id: \.self) { index in
                            if geometry.roads[index].count > 1 {
                                MapPolyline(coordinates: geometry.roads[index])
                                    .stroke(index == road || geometry.roads.count == 1 ? Color.brand : Color.textTertiary,
                                            lineWidth: Design.Space.s4)
                            }
                        }
                        ForEach(geometry.pins, id: \.index) { pin in
                            Annotation("Stop \(pin.index + 1)", coordinate: pin.coordinate) {
                                MapNumber(index: pin.index, selected: stops.contains(pin.index))
                            }
                        }
                        ForEach(geometry.ends.indices, id: \.self) { index in
                            Marker(geometry.ends[index].name, coordinate: geometry.ends[index].coordinate)
                        }
                    }
                } else {
                    Text("Map unavailable").foregroundStyle(Color.textSecondary)
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                        .background(Color.canvas)
                }
            }
            .uxScreen("map")
            .navigationTitle(map.title)
            #if os(iOS)
            .navigationBarTitleDisplayMode(.inline)   // a large title lies over the map's place names
            #endif
            .toolbar { ToolbarItem(placement: .confirmationAction) { Button("Done") { dismiss() } } }
        }
        .task {
            if initialGeometry == nil { loaded = await MapGeometry.load(map) }
        }
        #if os(macOS)
        .frame(minWidth: 480, minHeight: 400)
        #endif
    }
}
