# 食记 · FoodNote Coach

[English](README.md) · [最新 Release](https://github.com/EvanStrange27/foodnote-coach/releases/latest) · [代码与数据来源](THIRD_PARTY.md)

食记把 iPhone 上的拍照记餐和电脑上的健身教练连起来。拍下餐食，说明分食比例、碗数或实际吃掉的部分，核对食物和克数后再写入训记。电脑可以结合训记记录和自选的 Apple 健康摘要，生成日报、睡前报告与周报。App 和教练界面使用简体中文。

| 想做的事 | 准备条件 |
| --- | --- |
| 查训练、饮食、身体记录和训记计划 | Python 3.11 或更高版本，以及本人导出的相应训记授权指南 |
| 拍照估算份量、读取包装营养表 | iPhone App、支持视觉识别的兼容服务以及自己的 API Key |
| 核对运动、饮水、睡眠和营养来源 | iOS 17 或更高版本，按需授权，并与同一网络内的电脑配对 |
| 阅读报告、向教练反馈 | 已发布报告的配对电脑。互动教练还需要在本仓库目录打开本机 Codex 会话。 |

## 安装与更新

**iPhone** 可以在支持应用源的客户端（如 AltStore Classic）添加下面的固定地址。以后用同一应用源检查更新。订阅列出版本、安装包大小、所需权限，以及指向具体版本的下载地址。

```text
https://raw.githubusercontent.com/EvanStrange27/foodnote-coach/updates/source.json
```

手动更新可以收藏固定 IPA 下载链接。安装前，用支持 HealthKit 和后台交付权限的证书及描述文件签名。覆盖更新时沿用同一签名团队和安装时的 Bundle ID，才能继续访问原 App 的数据。公开版 Bundle ID 为 `org.foodnote.coach`。使用其他标识安装的版本有独立的数据容器。[最新未签名 IPA](https://github.com/EvanStrange27/foodnote-coach/releases/latest/download/FoodNote-unsigned.ipa) · [SHA-256 校验文件](https://github.com/EvanStrange27/foodnote-coach/releases/latest/download/SHA256SUMS)

**电脑端** 首次克隆仓库。Windows PowerShell 可运行以下命令。

```powershell
git clone https://github.com/EvanStrange27/foodnote-coach.git
cd foodnote-coach
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements-health.txt
.\.venv\Scripts\python coach.py --help
```

macOS 或 Linux 用 `python3 -m venv .venv` 创建环境，解释器为 `.venv/bin/python`。以后在同一目录更新。若接收端正在运行，先停止，更新后再启动。档案、草稿、报告和 SQLite 数据库均在 Git 忽略的 `private/` 中。

```powershell
git pull --ff-only
.\.venv\Scripts\python -m pip install -r requirements-health.txt
```

## 第一次使用

1. 从训记导出本人的 Agent 指南，放在仓库目录以外。登记路径后，先查一次当日训练。训练、饮食、身体和模版各自使用相应授权。
2. 要拍照记餐，在 iPhone 的「食记 → 设置」导入指南，填入视觉服务的 HTTPS Base URL、模型名和密钥。核对本人实际吃下的克数和对应营养。包装食品可保存标签，下次按克数、块数或份数复用。
3. Windows 电脑运行 `.\start-health.ps1 -Pair`，在「食记 → 设置 → 扫码配对电脑」扫描本地二维码，也可粘贴配对文本。在 iPhone 逐项选择 Apple 健康读取权限。
4. 电脑端先用 `briefing` 核对资料，再让教练根据实际记录写评语和发布报告。写入餐食、测量或训练模版前均须核对草稿并确认。按 `Asia/Shanghai` 划分自然日。推、拉、腿训练循环的起始日和动作来自本地档案。[教练操作指南](docs/coaching.zh-CN.md) · [iPhone 与配对说明](docs/iphone.zh-CN.md)

```powershell
.\.venv\Scripts\python coach.py use-guide "C:\path\to\your-xunji-guide.md"
.\.venv\Scripts\python coach.py training --full
.\.venv\Scripts\python coach.py week
```

## 数据去向

训记接收已授权的查询和确认提交的记录。视觉服务会收到主动选择识别的餐照和份量说明。配对电脑通过 HTTPS 接收健康摘要和标签裁图，报告及数据库保存在本机。启用 Codex 教练时，会话会收到提交的消息和相关教练上下文。启用 Bark 后，通知正文会发往其推送服务。指南、配对码和健康报告包含个人信息，分享问题附件前请核对内容。

## 代码继承与许可证

本仓库从食记项目的 Swift 客户端、Python 适配器、报告生成器和构建脚本整理而来。根据现有源码及可查历史，未发现整套 App 的上游 fork 或随仓库分发的第三方源码树。依赖自身的继承关系可以追到两条。Markdown 解析器从 JavaScript 的 `markdown-it` 移植而来。配对二维码库源于 `pyqrnative`，后者移植自 Kazuhiko Arase 的 JavaScript 二维码实现。训记动作名称按需从外部词表读取。Codex 和 Bark 分别通过本地进程协议和 HTTPS 接入。逐项许可证、接入文件和上游依据见清单。[第三方来源与继承关系](THIRD_PARTY.md)

项目自有代码采用 **GNU GPL 第 3 版**（SPDX `GPL-3.0-only`）。每个 Release 均提供与该未签名 IPA 对应的源码和构建说明。[许可证全文](LICENSE) · [构建与发布](docs/releasing.md)
