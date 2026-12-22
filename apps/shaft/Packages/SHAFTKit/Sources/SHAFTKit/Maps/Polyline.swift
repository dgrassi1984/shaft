import Foundation

public enum Polyline {
    /// Google encoded polyline, precision 5. Reject truncated or invalid paths in full.
    public static func decode(_ encoded: String) -> [MapCoordinate] {
        let bytes = Array(encoded.utf8)
        var index = 0
        var latitude = 0
        var longitude = 0
        var result: [MapCoordinate] = []

        func delta() -> Int? {
            var value = 0
            var shift = 0
            while index < bytes.count, shift <= 30 {
                let byte = Int(bytes[index]) - 63
                guard (0...63).contains(byte) else { return nil }
                index += 1
                value |= (byte & 31) << shift
                if byte < 32 { return value & 1 == 0 ? value >> 1 : ~(value >> 1) }
                shift += 5
            }
            return nil
        }

        while index < bytes.count {
            guard let lat = delta(), let lon = delta() else { return [] }
            latitude += lat
            longitude += lon
            guard abs(latitude) <= 9_000_000, abs(longitude) <= 18_000_000 else { return [] }
            result.append(MapCoordinate(latitude: Double(latitude) / 100_000,
                                        longitude: Double(longitude) / 100_000))
        }
        return result
    }

    /// Position along the closest segment, sufficient to put stops and vias in road order.
    static func position(of point: MapCoordinate, on path: [MapCoordinate]) -> Double? {
        guard path.count > 1 else { return nil }
        var best = Double.infinity
        var position = 0.0
        let scale = cos(point.latitude * .pi / 180)
        for index in 0..<(path.count - 1) {
            let a = path[index]
            let b = path[index + 1]
            let x = (point.longitude - a.longitude) * scale
            let y = point.latitude - a.latitude
            let dx = (b.longitude - a.longitude) * scale
            let dy = b.latitude - a.latitude
            let length = dx * dx + dy * dy
            let t = length == 0 ? 0 : min(1, max(0, (x * dx + y * dy) / length))
            let distance = pow(x - t * dx, 2) + pow(y - t * dy, 2)
            if distance < best {
                best = distance
                position = Double(index) + t
            }
        }
        return position
    }
}
