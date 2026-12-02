# 使用电脑教练

[English](coaching.md) · [返回首页](../README.zh-CN.md)

在项目根目录使用虚拟环境里的 Python。`use-guide` 只登记指南原文件的位置，也可用环境变量 `XUNJI_GUIDE` 选择文件。程序在需要时从原文读取对应权限。所有自然日按 `Asia/Shanghai` 计算。

| 命令 | 结果 |
| --- | --- |
| `python coach.py catalog` | 当前官方计划、Agent 训练模版和饮食模板 |
| `python coach.py training --full` | 指定日的训练组、重量和可用明细，默认今天 |
| `python coach.py week` | 最近七天训练和饮食，附最近 28 天体重 |
| `python coach.py meal-sync --refresh` | 核对当日训记和配对手机的营养合计 |
| `python coach.py labels` | 查看已同步的营养表、单位和裁图路径 |
| `python coach.py briefing --refresh` | 准备教练资料并列出来源时间 |

## 档案与报告

用 `coach.py profile --height-cm 身高 --target-kg 目标体重` 将本人数据保存在 `private/profile.json`。使用推、拉、腿循环时，按示例补充 `coaching.program`，填自己的起始日、动作、工作组、单位、重量和间歇。已有档案只合并所需字段。示例中的数值专供说明格式。[示例档案](../examples/profile.json)

1. 运行 `briefing --refresh`。可指定日期。`cycle_today`、`cycle_tomorrow` 和 `cycle_next_same` 给出当日、明日和下一次同课型的安排。`nutrition` 包含从训记读取的目标、登记值、差额和来源日期。体重、健康摘要和训练组均保留来源信息。
2. 教练根据本次资料撰写 UTF-8 JSON 评语。`headline`、`lead`、`sections` 分别是标题、重点和各节正文。章节可写 `title`、`paragraphs` 或 `items`。`nutrition_action` 和 `sleep_action` 可写具体餐次及睡眠安排。复核动作的主练与协同肌群、工作组、恢复和计重方式。
3. 用以下命令发布日报，类型也可取 `nightly` 或 `weekly`。首次发布用 `new`，修订前用 `report` 获取现有版本。截止时间取本次 briefing 返回的带时区时间戳。报告存于 `private/reports/教练/`。

```text
python coach.py publish-report daily YYYY-MM-DD --base new --cutoff ISO_TIMESTAMP --file private/editorial.json
python coach.py report daily YYYY-MM-DD
```

晚间反馈用 `training-feedback 训练日 "反馈内容"`，跨午夜也填实际训练日。`--pending` 表示仍在练。明确完成或休息后再传 `--completed`。如需调整计划，可用 `--plan-file` 及 `--next-split-file` 传完整次日和下次同课型处方。在各自的 `reason` 写明修改依据。

要从食记连接教练，在本仓库目录打开 Codex 会话，把该会话 UUID 填到 `private/coach-chat.json` 的 `thread_id`。若 `codex` 不在 PATH，可在同一文件设置 `binary`。已有 `bodybuilding-coach-daily` 本机任务时也可沿用它绑定的会话。按需在同一会话设 09:00 出日报、周日附周报，21:00 出睡前报告。服务电脑需要处于唤醒状态。

## 写入训记

- 身体测量用 `body-draft 日期 weight 公斤数`，先查看原值与服务端预检。
- 普通餐食先 `find-food` 查官方条目，再用 `food-draft 日期 lunch 搜索词 食物ID 克数`。同餐其他食物可用 `--also` 添加。包装食品可用 `--label 标签ID 数量 单位`。核对份量、单位、营养和首次创建的自定义食物。
- 用 `draft 草稿ID` 复核餐食或测量。本人明确确认后执行 `commit 草稿ID --confirmed`。提交途中连接中断时，先刷新并核对同日记录。
- 正式日报发布后，用 `plan-draft 日期` 预览训练模版。核对每组重量、热身、组间休息和目标模版，确认后用 `confirm-plan 草稿ID --confirmed` 提交。

其余命令见 `python coach.py --help`。历史归档进度见 `training-history status`。
