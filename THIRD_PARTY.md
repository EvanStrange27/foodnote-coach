# Code and data provenance · 第三方来源与继承关系

FoodNote Coach is a public snapshot of the existing FoodNote workspace. The starting workspace had no Git commits, upstream remote, submodules or dependency source trees. The SwiftUI client, HealthKit reader, local HTTPS receiver, Xunji adapters, training cycle and HTML report views are maintained here. The inventory below follows the imports, service calls and assets in this release. It describes the provenance that can be established from the available source.

食记从已有项目整理发布。原工作区没有可供追溯的 Git 提交、上游远程、子模块或内置第三方源码树。以下按源码中的导入、协议调用和资源引用列出可核实的关系。GPL-3.0-only 适用于食记自有代码。各依赖、外部服务和数据分别保留上游许可或使用条件。

## Dependencies with their own code lineage · 依赖自身的代码传承

| Upstream | Path into FoodNote | Provenance and terms |
| --- | --- | --- |
| `markdown-it` → `markdown-it-py` | `coach_markdown.py` imports `MarkdownIt` for coach messages. FoodNote supplies its own link and image rendering rules. | The Python package identifies itself as a port of the JavaScript parser and associated plugins. Both projects use MIT. 这是依赖库自身的移植链，食记通过 Python 包调用。 [Python port](https://github.com/executablebooks/markdown-it-py#markdown-it-py) · [JavaScript original](https://github.com/markdown-it/markdown-it) · [Python license](https://github.com/executablebooks/markdown-it-py/blob/master/LICENSE) |
| Kazuhiko Arase’s JavaScript QR encoder → `pyqrnative` → `python-qrcode` | `health_receiver.py` uses `qrcode` and its SVG image factory for the local pairing code. | Sam Curren ported the JavaScript library. The current Python package identifies `pyqrnative` as its fork parent. Its license includes Lincoln Loop’s BSD-3-Clause terms and the original MIT notice. 食记调用二维码生成包，项目内的配对协议单独实现。 [Upstream license and lineage](https://github.com/lincolnloop/python-qrcode/blob/main/LICENSE) |

## Other libraries and tools · 其他库与工具

| Project | Use in this release | Upstream terms |
| --- | --- | --- |
| `cryptography` | Desktop dependency. `health_receiver.py` generates the receiving computer’s EC key and X.509 TLS identity. | Apache-2.0 **or** BSD-3-Clause. [Upstream licensing](https://github.com/pyca/cryptography/blob/main/LICENSE) |
| `tzdata` and the IANA time zone database | On Windows, Python `zoneinfo` resolves `Asia/Shanghai` through the installed `tzdata` distribution. | The Python distribution is Apache-2.0. Its compiled IANA time zone data has its own provenance. [Python package](https://github.com/python/tzdata) · [License](https://github.com/python/tzdata/blob/master/LICENSE) · [IANA tzdb](https://www.iana.org/time-zones) |
| OpenAI Codex | Optional separate executable. `coach_chat.py` starts `codex app-server --stdio` and exchanges JSON-RPC messages with the owner’s chosen workspace chat. | The Codex CLI uses Apache-2.0. The separate executable and its source are distributed upstream. [Codex app server](https://github.com/openai/codex/tree/main/codex-rs/app-server) · [License](https://github.com/openai/codex/blob/main/LICENSE) |
| Playwright for Python | Optional test dependency in `tests/test_report_appearance.py`. WebKit renders a synthetic report in light, dark and print modes. | Apache-2.0 for the Python project. Browser binaries carry their own notices. [Playwright for Python](https://github.com/microsoft/playwright-python) |
| GitHub Actions | The release workflow uses checkout, setup-python, upload-artifact and download-artifact on hosted runners. These actions execute during CI. | Each action uses the MIT license. [Checkout](https://github.com/actions/checkout) · [Setup Python](https://github.com/actions/setup-python) · [Upload artifact](https://github.com/actions/upload-artifact) · [Download artifact](https://github.com/actions/download-artifact) |

The desktop dependencies are installed by pip. The unsigned IPA packages the Swift app and its resources. The iOS target uses the Apple SDK and platform frameworks, including SwiftUI, HealthKit and App Intents. The source tree contains the project’s chopsticks artwork and app icon. [Artwork](ios/Artwork/Chopsticks.svg) · [iOS target](ios/BodyCoach.xcodeproj/project.pbxproj)

## Data, service protocols and links · 数据、接口与外链

| Source | Relationship |
| --- | --- |
| Foveluy/Xunji-movements | `training_templates.catalog_names` reads the Markdown table on demand, extracts the Chinese movement names and caches them locally for seven days. The reviewed upstream revision contains a README and declares no repository license. The full table and cache are excluded from the distribution. 动作名用于匹配训记模版，仓库不收录整份动作库。 [Reviewed revision](https://github.com/Foveluy/Xunji-movements/tree/61064231da4bf9fcb37d2e23b29737271c0ab921) · [Integration](training_templates.py) |
| Xunji (训记) | `xunji.py` and `ios/BodyCoach/FoodAPI.swift` implement clients for endpoints documented in each user’s exported guide. Xunji supplies account data, official food search and template APIs. Users obtain their own guide and credentials. 服务、数据库、私人指南和授权均由训记提供。 [Desktop client](xunji.py) · [iOS client](ios/BodyCoach/FoodAPI.swift) |
| Bark / bark-server | `coach_push.py` sends JSON to Bark’s HTTP push endpoint. The Bark client and server are separate MIT-licensed projects. A user may configure a custom, commit-pinned public PNG for notifications. 食记只实现推送请求。 [Bark client](https://github.com/Finb/Bark) · [Push API](https://github.com/Finb/bark-server/blob/master/docs/API_V2.md) |
| Vision provider | `FoodAPI.swift` implements an OpenAI-compatible chat-completions request with image input and a structured response. Users choose the host, model and key. Photo processing is provided by that service under its own terms. [Client implementation](ios/BodyCoach/FoodAPI.swift) |
| PureGym | Some exercise cards open PureGym demonstration pages. The report’s inline diagrams are generated in `report_view.py`. Demonstration videos and page content remain on PureGym’s site. [Report implementation](report_view.py) · [Example destination](https://www.puregym.com/exercises/chest/bench-press/barbell-bench-press/) |
| AltStore Classic | The release script generates an update feed following the published source format. AltStore clients are distributed separately. 订阅文件遵循公开格式。 [Source format](https://faq.altstore.io/developers/make-a-source) · [Generator](scripts/release_assets.py) |
