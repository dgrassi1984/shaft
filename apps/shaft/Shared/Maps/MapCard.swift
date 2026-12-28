import MapKit
import SHAFTKit
import SwiftUI
#if os(iOS)
import UIKit
#else
import AppKit
#endif

private struct MapPictureKey: Hashable {
    let map: ChatMap
    let expired: Bool
    let road: Int
    let stops: Set<Int>
    let width: Int
    let dark: Bool
    let scale: CGFloat
}

@MainActor
private struct MapPicture {
    let geometry: MapGeometry
    let snapshot: MKMapSnapshotter.Snapshot?
}

/// Even an unsuccessful snapshot is cached. Polling the feed must not restart MapKit.
@MainActor
private enum MapPictures {
    private struct Entry {
        let key: MapPictureKey
        let picture: MapPicture
        let at: Date
    }

    private static var entries: [Entry] = []
    private static var pending: [MapPictureKey: Task<MapPicture?, Never>] = [:]

    static func picture(_ key: MapPictureKey) async -> MapPicture? {
        while !Task.isCancelled {
            entries.removeAll { Date().timeIntervalSince($0.at) > 3600 }
            if let entry = entries.first(where: { $0.key == key }) { return entry.picture }
            if let task = pending[key] { return await task.value }
            if pending.count >= 4, let task = pending.values.first {
                _ = await task.value
                continue
            }
            let task = Task {
                defer { pending[key] = nil }
                return await loadPicture(key)
            }
            pending[key] = task
            return await task.value
        }
        return nil
    }

    private static func loadPicture(_ key: MapPictureKey) async -> MapPicture? {
        let geometry = await MapGeometry.load(key.map)
        guard !Task.isCancelled else { return nil }
        var snapshot: MKMapSnapshotter.Snapshot?
        if let region = geometry.region {
            let options = MKMapSnapshotter.Options()
            options.region = region
            options.size = CGSize(width: CGFloat(key.width), height: MapCard.pictureHeight)
            #if os(iOS)
            options.traitCollection = UITraitCollection(traitsFrom: [
                UITraitCollection(userInterfaceStyle: key.dark ? .dark : .light),
                UITraitCollection(displayScale: key.scale)
            ])
            #else
            options.appearance = NSAppearance(named: key.dark ? .darkAqua : .aqua)
            #endif
            snapshot = try? await MKMapSnapshotter(options: options).start()
        }
        guard !Task.isCancelled else { return nil }
        let picture = MapPicture(geometry: geometry, snapshot: snapshot)
        entries.append(Entry(key: key, picture: picture, at: Date()))
        if entries.count > 24 { entries.removeFirst() }
        return picture
    }
}

struct MapCard: View {
    let map: ChatMap
    let instance: String
    @Environment(InstancesStore.self) private var instances
    @Environment(\.openURL) private var openURL
    @Environment(\.colorScheme) private var scheme
    @Environment(\.displayScale) private var scale
    @State private var pickedRoad: Int?
    @State private var excludedStops: Set<Int> = []
    @State private var saved: ChatMap?
    @State private var saving = false
    @State private var error: String?
    @State private var visible = false
    @State private var width = 0
    @State private var picture: MapPicture?
    @State private var pictureKey: MapPictureKey?
    @State private var showingMap = false
    @State private var placeItem: MKMapItem?
    @State private var placeTask: Task<Void, Never>?

    static let pictureHeight: CGFloat = 200
    private var current: ChatMap { saved ?? map }
    private var road: Int { current.isExpired ? 0 : pickedRoad ?? current.road }
    private var stops: Set<Int> { Set(current.stops.indices).subtracting(current.placesOnly ? [] : excludedStops) }
    private var key: MapPictureKey {
        MapPictureKey(map: current, expired: current.isExpired, road: road, stops: stops, width: width, dark: scheme == .dark, scale: scale)
    }
    private var apple: URL? { MapLinks.apple(current, road: road, stops: stops) }

    private func openApple(_ url: URL) {
        let destination = UXApp.mapsURL(url)
        if let shape = MapLinks.shape(destination) { NSLog("SHAFT Maps: card %@", shape) }
        openURL(destination)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            Button { showingMap = true } label: {
                GeometryReader { proxy in
                    ZStack {
                        Color.canvas
                        if pictureKey == key, let snapshot = picture?.snapshot, let geometry = picture?.geometry {
                            #if os(iOS)
                            Image(uiImage: snapshot.image).resizable()
                            #else
                            Image(nsImage: snapshot.image).resizable()
                            #endif
                            Canvas { context, _ in
                                draw(context, snapshot: snapshot, geometry: geometry)
                            }
                        } else {
                            Label(pictureKey == key ? "Map unavailable" : "Map", systemImage: "map")
                                .foregroundStyle(Color.textSecondary)
                        }
                    }
                    .onGeometryChange(for: Int.self) { Int($0.size.width.rounded()) } action: { width = $0 }
                    .frame(width: proxy.size.width, height: proxy.size.height)
                }
                .frame(height: Self.pictureHeight)
            }
            .buttonStyle(.plain)
            .accessibilityLabel("Open map")
            .onScrollVisibilityChange(threshold: 0.01) { visible = $0 }
            .task(id: visible && width > 0 ? key : nil) {
                guard visible, width > 0 else { return }
                let requested = key
                if pictureKey == requested { return }
                let next = await MapPictures.picture(requested)
                guard !Task.isCancelled, let next else { return }
                picture = next
                pictureKey = requested
            }

            Text(current.title)
                .font(.headline)
                .lineLimit(1)
                .padding(Design.Space.s12)
                .frame(maxWidth: .infinity, alignment: .leading)

            if current.stops.isEmpty, !current.isExpired {
                ForEach(current.roads.indices, id: \.self) { index in
                    rule
                    roadRow(index)
                }
                if current.roads.count > 1 {
                    rule
                    Button {
                        saveRoad()
                    } label: {
                        Label("My usual route", systemImage: current.isUsualRoad(road) ? "checkmark.circle.fill" : "star")
                            .foregroundStyle(Color.brand)
                            .padding(.horizontal, Design.Space.s12)
                            .frame(maxWidth: .infinity, minHeight: Design.Space.s20 + Design.Space.s24, alignment: .leading)
                            .contentShape(.rect)
                    }
                    .buttonStyle(.plain)
                    .disabled(saving || current.isUsualRoad(road))
                }
            } else {
                ForEach(current.stops.indices, id: \.self) { index in
                    rule
                    stopRow(index)
                }
            }
            if !current.placesOnly || current.stops.count == 1 {
                rule
                HStack(spacing: Design.Space.s8) {
                    Button(directionTitle) { if let apple { openApple(apple) } }
                        .buttonStyle(CompactAccentButton())
                        .disabled(apple == nil)
                    Spacer(minLength: 0)
                    Menu {
                        Button("Google Maps") {
                            if let url = MapLinks.google(current, road: road, stops: stops) { openURL(url) }
                        }
                        Button("Waze (destination only)") {
                            if let url = MapLinks.waze(current, stops: stops) { openURL(url) }
                        }
                        Button("Copy Link") { if let apple { Clipboard.copy(apple.absoluteString) } }
                    } label: {
                        Image(systemName: "ellipsis")
                            .foregroundStyle(Color.textSecondary)
                            .frame(minWidth: Design.Space.s20 + Design.Space.s24, minHeight: Design.Space.s20 + Design.Space.s24)
                    }
                    #if os(macOS)
                    .menuStyle(.borderlessButton)
                    .menuIndicator(.hidden)
                    #endif
                    .fixedSize()
                    .accessibilityLabel("More map actions")
                    .disabled(apple == nil)
                }
                .padding(.horizontal, Design.Space.s12)
                .padding(.vertical, Design.Space.s4)
            }
            if let error {
                Text(error).font(.footnote).foregroundStyle(Color.warning).padding(Design.Space.s12)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .elevatedBlock()
        .clipShape(RoundedRectangle(cornerRadius: Design.Radius.card, style: .continuous))
        .sheet(isPresented: $showingMap) {
            MapSheet(map: current, initialGeometry: pictureKey == key ? picture?.geometry : nil,
                     road: road, stops: stops)
        }
        .mapItemDetailSheet(item: $placeItem)
        .onChange(of: map) {
            saved = nil
            if let pickedRoad, !map.roads.indices.contains(pickedRoad) { self.pickedRoad = nil }
            excludedStops.formIntersection(map.stops.indices)
            if map.placesOnly { excludedStops.removeAll() }
        }
        .onDisappear { placeTask?.cancel() }
    }

    private var rule: some View {
        Rectangle().fill(Color.hairline).frame(height: 1 / max(1, scale))
    }

    private var directionTitle: String {
        if current.placesOnly { return "Open in Maps" }
        if stops.isEmpty { return "Directions" }
        return stops.count == 1 ? "Directions with 1 stop" : "Directions with \(stops.count) stops"
    }

    private func roadRow(_ index: Int) -> some View {
        let item = current.roads[index]
        let distance = (item.distanceM / 1000).formatted(.number.precision(.fractionLength(1)))
        return Button {
            pickedRoad = index
        } label: {
            HStack(spacing: Design.Space.s8) {
                Image(systemName: index == road ? "largecircle.fill.circle" : "circle")
                    .foregroundStyle(index == road ? Color.brand : Color.textSecondary)
                    .accessibilityHidden(true)
                VStack(alignment: .leading, spacing: Design.Space.s4) {
                    Text(item.name).lineLimit(1)
                    Text("\(minutes(item.durationS)) min · \(distance) km" + (item.tolls ? " · tolls" : ""))
                        .font(.callout).foregroundStyle(Color.textSecondary)
                }
                Spacer(minLength: 0)
            }
            .padding(.horizontal, Design.Space.s12)
            .padding(.vertical, Design.Space.s4)
            .frame(minHeight: Design.Space.s20 + Design.Space.s24)
            .contentShape(.rect)
        }
        .buttonStyle(.plain)
        .disabled(saving)
        .accessibilityAddTraits(index == road ? .isSelected : [])
    }

    private func stopRow(_ index: Int) -> some View {
        let stop = current.stops[index]
        let address = current.isExpired ? nil : stop.place.address
        let placeLabel = [stop.place.name, address ?? ""].filter { !$0.isEmpty }.joined(separator: ", ")
        let details = current.stopDetails(stop)
        return HStack(spacing: Design.Space.s8) {
            Button { openPlace(stop.place) } label: {
                HStack(spacing: Design.Space.s8) {
                    MapNumber(index: index, selected: stops.contains(index))
                    VStack(alignment: .leading, spacing: Design.Space.s4) {
                        Text(stop.place.name).lineLimit(1)
                        if let address, !address.isEmpty {
                            Text(address).font(.callout).foregroundStyle(Color.textSecondary).lineLimit(1)
                        }
                        if !details.isEmpty {
                            Text(details).font(.callout).foregroundStyle(Color.textSecondary)
                        }
                        if let note = stop.note { Text(note).font(.callout).foregroundStyle(Color.textSecondary) }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
                .padding(.vertical, Design.Space.s4)
                .frame(minHeight: Design.Space.s20 + Design.Space.s24)
                .contentShape(.rect)
            }
            .buttonStyle(.plain)
            .accessibilityLabel(["Stop \(index + 1)", placeLabel, details]
                .filter { !$0.isEmpty }.joined(separator: ", "))
            .accessibilityHint("Opens place details")
            if current.placesOnly {
                let url = MapLinks.apple(current, road: road, stops: [index])
                Button {
                    if let url { openApple(url) }
                } label: {
                    Image(systemName: "arrow.up.right.square")
                        .foregroundStyle(Color.brand)
                        .frame(minWidth: Design.Space.s20 + Design.Space.s24, minHeight: Design.Space.s20 + Design.Space.s24)
                        .contentShape(.rect)
                }
                .buttonStyle(.plain)
                .accessibilityLabel("Open \(placeLabel) in Maps")
                .disabled(url == nil)
            } else {
                Button {
                    if excludedStops.contains(index) { excludedStops.remove(index) }
                    else { excludedStops.insert(index) }
                } label: {
                    Image(systemName: stops.contains(index) ? "checkmark.circle.fill" : "circle")
                        .foregroundStyle(stops.contains(index) ? Color.brand : Color.textSecondary)
                        .frame(minWidth: Design.Space.s20 + Design.Space.s24, minHeight: Design.Space.s20 + Design.Space.s24)
                        .contentShape(.rect)
                }
                .buttonStyle(.plain)
                .accessibilityLabel("Include \(placeLabel)")
                .accessibilityValue(stops.contains(index) ? "Included" : "Excluded")
            }
        }
        .padding(.leading, Design.Space.s12)
    }

    private func minutes(_ seconds: Double) -> String {
        (seconds / 60).rounded().formatted(.number.precision(.fractionLength(0)))
    }

    private func saveRoad() {
        saving = true
        error = nil
        Task {
            defer { saving = false }
            do {
                saved = try await instances.client.saveUsualRoad(instance, map: current.id, road: road).map
                pickedRoad = nil
            } catch {
                self.error = APIError.from(error)?.message
            }
        }
    }

    private func openPlace(_ place: ChatMap.Place) {
        placeTask?.cancel()
        error = nil
        placeTask = Task {
            do {
                let item = try await MapGeometry.placeItem(place, expired: current.isExpired)
                guard !Task.isCancelled else { return }
                if let item { placeItem = item }
                else { error = "Place details unavailable." }
            } catch {
                if !Task.isCancelled { self.error = "Place details unavailable." }
            }
        }
    }

    private func draw(_ context: GraphicsContext, snapshot: MKMapSnapshotter.Snapshot, geometry: MapGeometry) {
        func point(_ coordinate: CLLocationCoordinate2D) -> CGPoint {
            let point = snapshot.point(for: coordinate)
            #if os(macOS)
            // AppKit's image has its origin at the bottom left, the canvas at the top left: the road came out upside down.
            return CGPoint(x: point.x, y: snapshot.image.size.height - point.y)
            #else
            return point
            #endif
        }
        for index in geometry.roads.indices.sorted(by: { ($0 == road ? 1 : 0) < ($1 == road ? 1 : 0) }) {
            var path = Path()
            path.addLines(geometry.roads[index].map { point($0) })
            context.stroke(path, with: .color(index == road || geometry.roads.count == 1 ? .brand : .textTertiary),
                           style: StrokeStyle(lineWidth: Design.Space.s4, lineCap: .round, lineJoin: .round))
        }
        for endpoint in geometry.ends {
            let at = point(endpoint.coordinate)
            let rect = CGRect(x: at.x - Design.Space.s4, y: at.y - Design.Space.s4,
                              width: Design.Space.s8, height: Design.Space.s8)
            context.fill(Path(ellipseIn: rect), with: .color(.brand))
        }
        for pin in geometry.pins {
            let at = point(pin.coordinate)
            let rect = CGRect(x: at.x - Design.Space.s12, y: at.y - Design.Space.s12,
                              width: Design.Space.s24, height: Design.Space.s24)
            context.fill(Path(ellipseIn: rect), with: .color(stops.contains(pin.index) ? .brand : .textSecondary))
            context.draw(Text("\(pin.index + 1)").font(Design.Text.pill).foregroundStyle(Color.onAccent), at: at)
        }
    }
}
