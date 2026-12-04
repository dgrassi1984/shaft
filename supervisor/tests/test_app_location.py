"""Guard: switching on an instance's "Your location" never asked the device for location access, so SHAFT never even
appeared in the iPhone's Location Services list, and the Mac had no location sharing to ask for at all (2026-12-04)."""
from __future__ import annotations

import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "apps" / "shaft"


def _targets() -> dict[str, str]:
    spec = (APP / "project.yml").read_text()
    targets = spec.split("\ntargets:\n", 1)[1].split("\nschemes:\n", 1)[0]
    return dict(re.findall(r"(?ms)^  ([\w-]+):\n(.*?)(?=^  \S|^\S|\Z)", targets))


class AppLocationTest(unittest.TestCase):
    def test_both_apps_can_ask_for_location(self):
        """Without a usage string the system drops the request silently; without the entitlement the hardened
        runtime refuses the Mac's location outright."""
        blocks = _targets()
        ios, mac = blocks["SHAFT-iOS"], blocks["SHAFT-macOS"]
        for key in ("NSLocationWhenInUseUsageDescription", "NSLocationAlwaysAndWhenInUseUsageDescription"):
            self.assertIn(f"        {key}: >-\n", ios)
        for key in ("NSLocationUsageDescription", "NSLocationWhenInUseUsageDescription"):
            self.assertIn(f"        {key}: >-\n", mac)
        self.assertIn("        com.apple.security.personal-information.location: true\n", mac)

    def test_location_sharing_is_shared_by_both_apps(self):
        self.assertTrue((APP / "Shared" / "Location" / "LocationSharing.swift").is_file())
        self.assertFalse(list((APP / "iOS").glob("Location*.swift")), "location sharing must build for the Mac too")
        settings = (APP / "Shared" / "Settings" / "SettingsView.swift").read_text()
        self.assertNotRegex(settings, r"#if os\(iOS\)\s*\n\s*case \.location")
        mac = (APP / "macOS" / "SHAFTApp.swift").read_text()
        self.assertEqual(mac.count(".environment(delegate.locationSharing)"), 2)  # main window and Settings window
        self.assertIn("didBecomeActiveNotification)) { _ in\n                    delegate.locationSharing.becameActive()", mac)

    def test_instance_switch_shares_this_device(self):
        """The bug itself: the Access switch only changed the server's grant, so nothing ever asked the system."""
        access = (APP / "Shared" / "Settings" / "InstanceSettingsView.swift").read_text()
        row = access.split("private func locationRow(", 1)[1].split("\n    private func ", 1)[0]
        self.assertIn('AccessGrant(grant: "location"', row)
        self.assertIn("locationSharing?.shareForInstanceAccess(using: client)", row)
        self.assertIn("LocationPermissionHelp()", row)
        sharing = (APP / "Shared" / "Location" / "LocationSharing.swift").read_text()
        ask = sharing.split("private func requestPermissionIfNeeded(", 1)[1].split("\n    }\n", 1)[0]
        self.assertIn("authorization == .notDetermined", ask)
        self.assertIn("requestWhenInUseAuthorization()", ask)
        for caller in ("func setEnabled(", "func becameActive()", "func refresh()", "func shareForInstanceAccess("):
            body = sharing.split(caller, 1)[1].split("\n    }\n", 1)[0]
            self.assertTrue("requestPermissionIfNeeded(" in body or "setEnabled(true)" in body, caller)


if __name__ == "__main__":
    unittest.main()
