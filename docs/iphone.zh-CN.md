# iPhone 与本机接收端

[English](iphone.md) · [返回首页](../README.zh-CN.md)

可以从 Release 下载未签名 IPA，也可用 Xcode 构建。签名描述文件需支持 `com.apple.developer.healthkit` 和 `com.apple.developer.healthkit.background-delivery`。使用自己的已登记标识时，先在 Xcode 的 BodyCoach target 修改 Bundle Identifier，再构建。在 Mac 可用 `bash scripts/verify-signed.sh 已签名.ipa 描述文件.mobileprovision 原始未签名.ipa` 核对签名权限、配置与启动资源。[构建步骤](releasing.md)

## 记一餐

在「食记 → 设置」导入个人训记指南。要识别图片，再填写兼容视觉服务的 HTTPS Base URL、模型名和密钥。拍照或按顺序选取最多六张照片，说明各图关系、分食比例和实际剩余量。普通食物匹配训记条目，包装食品读取营养表、单位和份量。在核对页确认本人吃下的克数和营养。首次创建包装食品会列出自定义条目。已提交的原草稿保留回执。密钥保存在 iPhone 钥匙串。

## 配对与核对来源

1. Windows 完成首页依赖安装后，在项目目录运行 `.\start-health.ps1 -Pair`。多个网络接口可加 `-Address 本机局域网IP`。其他平台可在虚拟环境运行 `python coach.py health-serve --host 本机局域网IP --pair`。扫码文件和同内容文本保存在 `private/`，十分钟有效。
2. 手机和电脑接入同一网络，在「食记 → 设置」扫码或粘贴配对文本。在 Apple 健康逐项选择读取权限。初次配对读取近期每日汇总，并分批回补可读取的运动摘要。
3. 平时通过食记登记餐食，在训记原生 App 记录实际饮水。食记按来源和日期核对健康中的膳食能量及宏量营养。电脑用 `meal-sync 日期 --refresh` 查看同日来源及差额。已配对的电脑恢复在线后，在手机打开食记可继续补传。
4. 日常启动接收端用 `.\start-health.ps1`。Windows 可用 `.\health-tray.ps1 -Address 已配对的局域网IP -Install` 安装托盘入口。电脑地址或证书变化后重新配对。

Apple 健康导出的 XML 或 ZIP 可以用 `python coach.py health-sources 文件 起始日 截止日` 离线核对。`training-history import --health-export 文件` 可同时导入其中的运动摘要。

## 通知

在「食记 → 设置 → 通知」分别开启教练报告、教练回复或饭点提醒。若需要电脑通过 Bark 推送，把本人设备 URL 写入 `private/coach-bark.json` 的 `url` 字段。`icon` 可选，支持指向 GitHub 固定提交的公开 PNG。`python coach.py bark-test` 会发送一条测试通知。饭点正文可能包含营养信息。[Bark 推送接口](https://github.com/Finb/bark-server/blob/master/docs/API_V2.md)
