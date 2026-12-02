# Using the desktop coach

[简体中文](coaching.zh-CN.md) · [Home](../README.md)

Run commands in the installed virtual environment from the repository root. Dates use `Asia/Shanghai`. The guide path can also be supplied through `XUNJI_GUIDE`. The CLI reads each credential from the original guide when it needs it.

| Command | Result |
| --- | --- |
| `python coach.py catalog` | Current Xunji plans, agent templates and diet templates |
| `python coach.py training --full` | Today's recorded sets and available training details |
| `python coach.py week` | Seven days of training and nutrition with a 28-day weight window |
| `python coach.py meal-sync --refresh` | Compare the daily Xunji totals with the paired iPhone snapshot |
| `python coach.py labels` | Search the local label library and inspect crop paths |
| `python coach.py briefing --refresh` | Assemble report inputs with source timestamps |

## Profile, schedule and reports

Use `coach.py profile --height-cm HEIGHT --target-kg TARGET` to set your own measurements in `private/profile.json`. For the optional push/pull/legs cycle, the example profile shows the required data shape. Set your actual start date, movements, weights, units and working sets before merging its `coaching` object into your local profile. The sample’s numbers are fixture values. [Example profile](../examples/profile.json)

The coach uses a fresh briefing to write the editorial JSON. The daily report, evening review and weekly schedule are separate local HTML files. Set the report kind to `daily`, `nightly` or `weekly`. Use the briefing’s timezone-aware `cutoff` in the command below. The initial revision uses `new`. Read the latest version with `report` before editing a published report.

```text
python coach.py publish-report daily YYYY-MM-DD --base new --cutoff ISO_TIMESTAMP --file private/editorial.json
python coach.py report daily YYYY-MM-DD
```

For a paired phone to reach the coach, open this checkout as a Codex workspace. Put that chat’s UUID in the `thread_id` field of `private/coach-chat.json`. Add an optional `binary` path if `codex` is outside PATH. A pre-existing local `bodybuilding-coach-daily` automation can also provide its target chat. If you choose to schedule reports, configure a 09:00 briefing and a 21:00 review in the same chat, with a weekly review on Sunday. The computer must be awake and the receiver running to serve the phone.

## Confirm a write

- **Body measurement.** Run `body-draft YYYY-MM-DD weight KG` and review the server dry run.
- **Meal.** Search with `find-food`, then use `food-draft YYYY-MM-DD lunch SEARCH_TERM FOOD_ID GRAMS`. For a saved package use `--label LABEL_ID COUNT UNIT`. Check the portion, nutrients and any custom-food creation.
- **Training template.** After the formal daily report, run `plan-draft YYYY-MM-DD`. Review each set and the version of the target template.

Use `draft DRAFT_ID` to inspect a meal or measurement draft. After explicit confirmation, submit the same ID with `commit DRAFT_ID --confirmed`. For a training template use `confirm-plan DRAFT_ID --confirmed`. If the outcome is uncertain, refresh the source record and reconcile it before retrying. Run `python coach.py --help` for the full command list.
