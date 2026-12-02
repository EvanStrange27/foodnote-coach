# Build and publish

The iPhone app targets iOS 17 and uses iOS 26 SDK features with availability checks. The automated build selects Xcode 26.3 on macOS. The desktop coach requires Python 3.11 or later.

## Build locally

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-health.txt
.venv/bin/python -m unittest discover -s tests
bash scripts/build-ios.sh
```

The unsigned IPA is written to `build/FoodNote-<version>-unsigned.ipa`. Its packaging checks include the launch storyboard, assets, recognition schema, App Intents metadata and absence of a signing profile. To build for a personal HealthKit-enabled identifier, change the BodyCoach target’s Bundle Identifier in Xcode first. Sign with a matching development or distribution identity and verify via `scripts/verify-signed.sh`.

## Publish a version

1. Update `CFBundleShortVersionString` and increment `CFBundleVersion` in `ios/BodyCoach/Info.plist`. Keep `org.foodnote.coach` for the public distribution.
2. Add `docs/releases/vX.Y.Z.md` with the release notes. Commit the changes to `main` and check the build. Tag the same commit `vX.Y.Z` and push the tag.
3. GitHub Actions builds and tests the public checkout. On the tag it publishes the unsigned IPA, `SHA256SUMS` and `source.json`, then updates the single-file `updates` branch. The feed preserves earlier versions and uses immutable, tag-specific download links. Release assets and corresponding source are available on the tag’s Release page.

To verify a downloaded release, put `FoodNote-unsigned.ipa`, `source.json` and `SHA256SUMS` together. Run `shasum -a 256 -c SHA256SUMS` on macOS or `sha256sum -c SHA256SUMS` on Linux. In PowerShell use `Get-FileHash .\FoodNote-unsigned.ipa -Algorithm SHA256` and compare against the matching line.

The stable source URL is `https://raw.githubusercontent.com/EvanStrange27/foodnote-coach/updates/source.json`. The stable manual download is `https://github.com/EvanStrange27/foodnote-coach/releases/latest/download/FoodNote-unsigned.ipa`. [Build workflow](../.github/workflows/release.yml) · [AltStore source format](https://faq.altstore.io/developers/make-a-source)
