"""Guard: + → Take Photo in the iPhone and iPad composer opens the camera. Without NSCameraUsageDescription iOS ends the
app the moment the camera is asked for, so the usage string must stay in the iOS target (2026-12-14)."""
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


class AppCameraTest(unittest.TestCase):
    def test_ios_app_can_ask_for_the_camera(self):
        self.assertIn("        NSCameraUsageDescription: >-\n", _targets()["SHAFT-iOS"])

    def test_composer_offers_take_photo_on_ios_only(self):
        composer = (APP / "Shared" / "Composer" / "ComposerView.swift").read_text()
        menu = composer.split("private var attachMenu: some View {", 1)[1].split(".iconMenu()", 1)[0]
        self.assertRegex(menu, r'#if os\(iOS\)\s*\n\s*if CameraAccess\.isAvailable \{\s*\n\s*Button\(action: takePhoto\)')
        camera = (APP / "Shared" / "Attachments" / "CameraCapture.swift").read_text()
        self.assertTrue(camera.startswith("#if os(iOS)\n") and camera.rstrip().endswith("#endif"))

    def test_issue_527_voice_camera_framing_and_flash(self):
        camera = (APP / "Shared" / "Voice" / "VoiceCamera.swift").read_text()
        self.assertRegex(camera, r"(?m)\.videoGravity = \.resizeAspect$")
        self.assertNotIn(".resizeAspectFill", camera)
        self.assertRegex(camera, r"supportedFlashModes\.contains\(mode\)\s*\{\s*settings\.flashMode = mode")


if __name__ == "__main__":
    unittest.main()
