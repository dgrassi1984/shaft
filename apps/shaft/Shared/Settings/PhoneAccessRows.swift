import SHAFTKit
import SwiftUI

#if os(macOS)
import AppKit
import CoreImage
import CoreImage.CIFilterBuiltins

/// Settings → Services → "Use SHAFT from iPhone, iPad or Android" (Mac, an install on this Mac): adds Tailscale later,
/// then shows the pairing link and its QR code. Every state says what to do next, with the server's own words when it refused.
struct PhoneAccessRows: View {
    let access: PhoneAccess

    var body: some View {
        VStack(alignment: .leading, spacing: Design.Space.s8) {
            Text("Use SHAFT from iPhone, iPad or Android").font(.headline)
            switch access.state {
            case .idle:
                Text("Reach this Mac's SHAFT from your phone or tablet over your private Tailscale network. "
                     + "It keeps working on this Mac as it does now.")
                    .font(.footnote).foregroundStyle(Color.textSecondary)
                Button("Set up") { access.start() }.foregroundStyle(Color.brand)
            case .missingApp:
                Text("Tailscale is not installed on this Mac. Install it, open it and sign in, then come back here.")
                    .foregroundStyle(Color.textSecondary)
                HStack(spacing: Design.Space.s16) {
                    Link("Get Tailscale", destination: PhoneAccess.tailscaleDownload).foregroundStyle(Color.brand)
                    Button("Check again") { access.start() }.foregroundStyle(Color.brand)
                }
            case .working(let what):
                HStack(spacing: Design.Space.s8) {
                    ProgressView().controlSize(.small)
                    Text(what).foregroundStyle(Color.textSecondary)
                }
            case .failed(let message):
                Text(message).foregroundStyle(Color.warning).textSelection(.enabled)
                Button("Try again") { access.start() }.foregroundStyle(Color.brand)
            case .link(let link, let minutes):
                Text("On your iPhone or iPad, open the SHAFT app and paste this link. "
                     + "On an Android phone, open SHAFT Desk and scan the code. It works once, for \(minutes) minutes.")
                    .font(.footnote).foregroundStyle(Color.textSecondary)
                if let qrCode = PairingQR.image(for: link) {
                    Image(nsImage: qrCode)
                        .interpolation(.none)
                        .resizable()
                        .frame(width: 160, height: 160)
                        .accessibilityLabel("Pairing QR code")
                }
                Text(link).font(.footnote.monospaced()).textSelection(.enabled).lineLimit(3)
                HStack(spacing: Design.Space.s16) {
                    Button("Copy link") {
                        NSPasteboard.general.clearContents()
                        NSPasteboard.general.setString(link, forType: .string)
                    }.foregroundStyle(Color.brand)
                    Button("New link") { access.newLink() }.foregroundStyle(Color.brand)
                }
            }
        }
        .onDisappear { access.stop() }      // leaving Settings or closing its window ends what runs
    }
}

private enum PairingQR {
    static func image(for link: String) -> NSImage? {
        let filter = CIFilter.qrCodeGenerator()
        filter.message = Data(link.utf8)
        filter.correctionLevel = "M"
        guard let code = filter.outputImage else { return nil }

        // The generator renders one pixel per module. Add four white modules on each side.
        let bounds = code.extent.insetBy(dx: -4, dy: -4)
        let background = CIImage(color: CIColor(red: 1, green: 1, blue: 1)).cropped(to: bounds)
        let image = code.composited(over: background)
        guard let bitmap = CIContext().createCGImage(image, from: bounds) else { return nil }
        return NSImage(cgImage: bitmap, size: bounds.size)
    }
}
#endif
