"""Build the public update catalog and checksums from the actual unsigned IPA."""

import argparse
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import plistlib
import re
import shutil
from zipfile import ZipFile


APP_ID = "org.foodnote.coach"
IPA_NAME = "FoodNote-unsigned.ipa"
ROOT = Path(__file__).resolve().parents[1]


def version_key(value):
    if not re.fullmatch(r"(?:0|[1-9]\d*)(?:\.(?:0|[1-9]\d*)){2}", value):
        raise ValueError("Use a three-part release version such as 1.4.2.")
    return tuple(map(int, value.split(".")))


def release_assets(ipa, repository, tag, date, output, previous=None):
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repository):
        raise ValueError("Expected a GitHub owner and repository.")
    if not tag.startswith("v"):
        raise ValueError("A release tag must start with v.")
    key = version_key(tag[1:])
    datetime.fromisoformat(date)
    with ZipFile(ipa) as archive:
        members = archive.namelist()
        if any(not name.startswith("Payload/BodyCoach.app/") or ".." in name.split("/")
               for name in members):
            raise ValueError("Unexpected IPA payload.")
        if any("_CodeSignature" in name.split("/") or name.endswith(".mobileprovision")
               for name in members):
            raise ValueError("The public IPA must be unsigned.")
        info = plistlib.loads(archive.read("Payload/BodyCoach.app/Info.plist"))
    if info["CFBundleIdentifier"] != APP_ID or info["CFBundleShortVersionString"] != tag[1:]:
        raise ValueError("The IPA's identity or version does not match the release.")

    website = f"https://github.com/{repository}"
    raw = f"https://raw.githubusercontent.com/{repository}"
    version = {
        "version": tag[1:], "buildVersion": str(info["CFBundleVersion"]),
        "date": date, "size": ipa.stat().st_size, "minOSVersion": info["MinimumOSVersion"],
        "downloadURL": f"{website}/releases/download/{tag}/{IPA_NAME}",
    }
    versions = []
    if previous:
        old = json.loads(previous.read_text(encoding="utf-8"))
        prior_app, = old["apps"]
        if prior_app["bundleIdentifier"] != APP_ID:
            raise ValueError("The previous source belongs to a different app.")
        versions = prior_app["versions"]
        if any(version_key(v["version"]) >= key for v in versions):
            raise ValueError("The release version must increase.")
    entitlements = plistlib.loads((ROOT / "ios/BodyCoach/BodyCoach.entitlements").read_bytes())
    feed = {
        "name": "FoodNote Coach", "identifier": APP_ID + ".source",
        "sourceURL": f"{raw}/updates/source.json", "website": website,
        "apps": [{
            "name": "食记 · FoodNote", "bundleIdentifier": APP_ID, "developerName": "FoodNote Coach",
            "localizedDescription": "Review photo-based meal drafts, reconcile HealthKit summaries and read your coaching reports. 简体中文界面。",
            "iconURL": f"{raw}/{tag}/ios/BodyCoach/Assets.xcassets/AppIcon.appiconset/AppIcon.png",
            "versions": [version, *versions],
            "appPermissions": {
                "entitlements": list(entitlements),
                "privacy": {k: v for k, v in info.items() if k.endswith("UsageDescription")},
            },
        }], "news": [],
    }
    output.mkdir(parents=True, exist_ok=True)
    dest = output / IPA_NAME
    shutil.copyfile(ipa, dest)
    source = output / "source.json"
    source.write_text(json.dumps(feed, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    checksums = "".join(f"{sha256(p.read_bytes()).hexdigest()}  {p.name}\n" for p in (dest, source))
    (output / "SHA256SUMS").write_text(checksums, encoding="ascii", newline="\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ipa", type=Path)
    parser.add_argument("repository")
    parser.add_argument("tag")
    parser.add_argument("date", help="ISO 8601 release date or timestamp")
    parser.add_argument("output", type=Path)
    parser.add_argument("--previous", type=Path)
    args = parser.parse_args()
    release_assets(args.ipa, args.repository, args.tag, args.date, args.output, args.previous)
