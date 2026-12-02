# iPhone and local receiver

[简体中文](iphone.zh-CN.md) · [Home](../README.md)

Download the unsigned iPhone build from Releases or build it in Xcode. Your signing profile must allow both `com.apple.developer.healthkit` and `com.apple.developer.healthkit.background-delivery`. To use your own registered bundle ID, set the BodyCoach target’s bundle identifier before building. On a Mac, verify a signed IPA with `bash scripts/verify-signed.sh signed.ipa profile.mobileprovision original-unsigned.ipa`. [Build instructions](releasing.md)

## Capture a meal

In 食记 → 设置, import your Xunji guide. For recognition, enter your compatible vision provider’s HTTPS base URL, model and key. Take a picture or select up to six in order. Describe shared dishes, leftovers and portions in the note. Review the matched food and estimated grams, or the packaging basis, label units and quantity. The confirmation screen also shows any custom food to create. The app keeps credentials in the iOS Keychain and stores the draft and receipt on the phone.

## Pair the computer

In the installed desktop checkout, run `.\start-health.ps1 -Pair` on Windows. If the computer has multiple LAN interfaces, add `-Address YOUR_LAN_IP`. On other platforms run `python coach.py health-serve --host YOUR_LAN_IP --pair` from the virtual environment. The receiver writes a QR code and equivalent text under `private/`. The code is valid for ten minutes. Scan or paste it in the app’s settings while on the same network.

Choose individual HealthKit read permissions on the phone. The initial sync includes recent daily summaries and backfills readable workouts in batches. The receiver reconciles workouts by source and time. Use the Xunji native app for water, the reviewed meal workflow for food, and `meal-sync` to compare the same date and source. Reopen the iPhone app to refresh when the receiver becomes available.

For everyday use run `.\start-health.ps1`. Windows also has an optional tray launcher, `.\health-tray.ps1 -Address YOUR_LAN_IP -Install`. To change the paired computer address or certificate, pair again.

## Optional notifications

Enable reports, coach replies and meal reminders in 食记 → 设置 → 通知. To enable Bark delivery from the computer, place your personal Bark device URL in the `url` field of `private/coach-bark.json`. An optional `icon` may point to a public PNG pinned to a full Git commit on raw.githubusercontent.com. Run `python coach.py bark-test` to send a test. Reminder bodies can contain nutrition information. [Bark API](https://github.com/Finb/bark-server/blob/master/docs/API_V2.md)
