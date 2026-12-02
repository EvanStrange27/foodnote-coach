# FoodNote Coach · 食记

[简体中文](README.zh-CN.md) · [Latest release](https://github.com/EvanStrange27/foodnote-coach/releases/latest) · [Code and data provenance](THIRD_PARTY.md)

FoodNote Coach connects a Chinese-language iPhone food diary with a Python coaching workspace on your computer. Photograph a meal, describe the portion you ate, and review the matched foods and nutrition before saving to Xunji (训记). The desktop coach combines Xunji records with optional Apple Health summaries to produce daily, evening and weekly reports.

| What you want to do | What you need |
| --- | --- |
| Review training, meals, body measurements or Xunji plans | Python 3.11+ and your own Xunji agent guide with the relevant permissions |
| Estimate portions or read a nutrition label from photos | The iPhone app, a compatible vision service and your own API key |
| Reconcile HealthKit workouts, water, sleep and nutrients with Xunji | iOS 17+, the permissions you choose, and a paired computer on the same network |
| Read reports or send feedback to the coach | A paired computer with published reports. Interactive coaching also uses a local Codex chat opened in this checkout. |

## Install and update

**iPhone.** Add this URL once in a source-compatible client such as AltStore Classic. The feed carries the current version, file size, requested permissions and a version-specific download link.

```text
https://raw.githubusercontent.com/EvanStrange27/foodnote-coach/updates/source.json
```

For manual updates, bookmark the permanent IPA link. Sign the downloaded app with an identity and provisioning profile that support HealthKit and background delivery. Keep the same signing team and installed bundle identifier across updates to retain access to the app’s data. The public build uses `org.foodnote.coach`. A build installed under a different identifier has a separate data container. [Latest unsigned IPA](https://github.com/EvanStrange27/foodnote-coach/releases/latest/download/FoodNote-unsigned.ipa) · [SHA-256 checksums](https://github.com/EvanStrange27/foodnote-coach/releases/latest/download/SHA256SUMS)

**Desktop.** Clone the repository once. These commands use PowerShell on Windows.

```powershell
git clone https://github.com/EvanStrange27/foodnote-coach.git
cd foodnote-coach
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements-health.txt
.\.venv\Scripts\python coach.py --help
```

On macOS or Linux, create the environment with `python3 -m venv .venv` and use `.venv/bin/python`. To update an existing clone, stop the receiver if it is running, run the commands below in that clone, then restart the receiver. Your local settings, drafts, reports and SQLite database live in the ignored `private/` directory.

```powershell
git pull --ff-only
.\.venv\Scripts\python -m pip install -r requirements-health.txt
```

## First use

1. Export your personal agent guide from Xunji. Keep it outside the checkout. Register its path, then try a read. Training, nutrition, body measurements and templates have separate authorizations.
2. For photo logging, open 食记 → 设置 on the iPhone, import your guide and enter the HTTPS base URL, model name and key for your vision provider. Review the estimated grams and the nutrition of the actual portion. Packaged foods can reuse a saved label and portion size.
3. To receive Apple Health data on Windows, run `.\start-health.ps1 -Pair` in the checkout. Scan the local QR code from 食记 → 设置 → 扫码配对电脑. You can also paste the generated pairing text. Select individual HealthKit read permissions on the phone.
4. In the desktop coach, review the daily briefing before publishing a report. Meal entries, measurements and training templates each have a review and confirmation step. Daily boundaries use `Asia/Shanghai`. The optional push/pull/legs cycle reads the start date and templates from the local profile. [Coaching guide](docs/coaching.md) · [iPhone and receiver setup](docs/iphone.md)

```powershell
.\.venv\Scripts\python coach.py use-guide "C:\path\to\your-xunji-guide.md"
.\.venv\Scripts\python coach.py training --full
.\.venv\Scripts\python coach.py week
```

## Where the data goes

Xunji receives the queries and writes you authorize. The configured vision provider receives the selected photos and portion notes for recognition. The paired HTTPS receiver stores HealthKit summaries, label crops and reports on your computer. The optional Codex chat receives the messages and coaching context you submit. Enabling Bark sends notification text to its push service. Review signed-in issue attachments before sharing them, since pairing codes, exported guides and health reports contain private data.

## Code lineage and license

The Swift app, Python adapters, report generator and build scripts come from the FoodNote Coach workspace. The published source tree and available history identify no parent application fork or vendored third-party source tree. Two libraries have an upstream code lineage of their own. The Python Markdown renderer is a port of `markdown-it`, and the QR library descends from `pyqrnative` and Kazuhiko Arase’s JavaScript QR code library. Xunji movement names are fetched as reference data. Codex and Bark are separate services or processes accessed by protocol. The inventory identifies each integration, license and source file. [Third-party provenance](THIRD_PARTY.md)

Project-developed code is licensed under **GNU GPL version 3 only** (SPDX `GPL-3.0-only`). Every release links the corresponding source and the build instructions for its unsigned IPA. [License](LICENSE) · [Build and release](docs/releasing.md)
