import json
from hashlib import sha256
from pathlib import Path
import plistlib
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from scripts.release_assets import APP_ID, IPA_NAME, release_assets


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.ipa = self.root / "candidate.ipa"
        self.dest = self.root / "out"

    def build(self, version, previous=None, signed=False):
        info = {"CFBundleIdentifier": APP_ID, "CFBundleShortVersionString": version,
                "CFBundleVersion": "20", "MinimumOSVersion": "17.0",
                "NSHealthShareUsageDescription": "Test permission"}
        with ZipFile(self.ipa, "w") as archive:
            archive.writestr("Payload/BodyCoach.app/Info.plist", plistlib.dumps(info))
            if signed:
                archive.writestr("Payload/BodyCoach.app/embedded.mobileprovision", b"fixture")
        release_assets(self.ipa, "example/foodnote", "v" + version, "2020-01-01", self.dest, previous)

    def test_update_keeps_version_pinned_downloads_permissions_and_hashes(self):
        self.build("1.4.2")
        prior = self.dest / "source.json"
        self.build("1.4.3", prior)
        feed = json.loads(prior.read_text(encoding="utf-8"))
        app, = feed["apps"]
        self.assertEqual(feed["sourceURL"], "https://raw.githubusercontent.com/example/foodnote/updates/source.json")
        self.assertEqual([v["version"] for v in app["versions"]], ["1.4.3", "1.4.2"])
        for v in app["versions"]:
            self.assertIn("/releases/download/v" + v["version"] + "/", v["downloadURL"])
        self.assertEqual(app["versions"][0]["size"], self.ipa.stat().st_size)
        self.assertIn("com.apple.developer.healthkit", app["appPermissions"]["entitlements"])
        self.assertEqual(app["appPermissions"]["privacy"], {"NSHealthShareUsageDescription": "Test permission"})
        self.assertEqual((self.dest / IPA_NAME).read_bytes(), self.ipa.read_bytes())
        for line in (self.dest / "SHA256SUMS").read_text().splitlines():
            digest, name = line.split("  ")
            self.assertEqual(sha256((self.dest / name).read_bytes()).hexdigest(), digest)
        with self.assertRaisesRegex(ValueError, "increase"):
            self.build("1.4.2", prior)

    def test_refuses_a_personally_signed_archive(self):
        with self.assertRaisesRegex(ValueError, "unsigned"):
            self.build("1.4.2", signed=True)
        self.assertFalse(self.dest.exists())
