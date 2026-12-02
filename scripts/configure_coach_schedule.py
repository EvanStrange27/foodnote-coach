"""将项目既有的本机 Codex heartbeat 配置为同会话的早报与晚报。"""

from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import tomllib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from coach_reports import save_text
from xunji import SHANGHAI

MORNING = "bodybuilding-coach-daily"
NIGHT = "bodybuilding-coach-nightly"
PROMPTS = {
    MORNING: "北京时间 09:00 的健身教练早报。如果提前唤醒，可先取数，等北京时间到 09:00 再发布。按 AGENTS.md、README 运行 python -X utf8 coach.py briefing --refresh。先读昨晚的明日预览和仍适用的最近同课型反馈，复核最新实练、睡眠、本人记录的恢复状态。沿用适用的动作卡，在 plan_review 说明相对预览保留或改变的处方及原因。缺少反馈也发布。以 nutrition 当日的训记目标、过去七天记全日和已登记餐食、最近晨重及档案目标体重，给出每餐食物份量和训练前后安排；按本人的档案目标评估，沿用历史目标注明日期。睡眠引用已同步的北京日期和实际时长。publish-report daily 发布 HTML，周日同时 publish-report weekly。核对回传版本并给出报告链接。只有本人明确确认正式日报的当天草稿后才可写入训记。",
    NIGHT: "北京时间 21:00 睡前复盘。若提前唤醒，可先准备训练复盘，等到 21:00 再刷新一次当天饮食后发布。按 AGENTS.md、README 运行 python -X utf8 coach.py briefing --refresh，对照当天实练和上次工作组，核对同源健康摘要与恢复。将 21:00 已登记的餐食视为当天主要摄入，通常直接评估。只有本人明确说漏记或没有餐食数据时才说明实际资料状况。按 nutrition 逐项列出热量、蛋白质、碳水、脂肪、饮水的已登记值、目标、完成率、差额与来源日期，目标以本人的训记设置为准。用 food 里的具体餐次、食物、份量和 nutrition 的差额写 nutrition_action，说明今天哪些食物贡献了足够或偏少的营养、今晚还饿可吃什么和多少、已经饱了明天哪一餐怎么调整。目标已达到或超过时也给出下一餐搭配。不要追问是否记全，也不要求在睡前补足全天差额。publish-report nightly 发布当日 HTML，核对版本、给链接并问一至两个记录尚未回答的问题。收到反馈后马上用 training-feedback 归到原训练日，按需 --plan-file 与 --next-split-file 分别传次日及下一个实际同课型的完整处方，分别解释依据。临时休息则顺延，下次同课型恰在明天时合并，同一动作的重量、组次和休息写清楚。正式日报发布后再等本人确认导入。",
}


def main():
    root = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
    folder = root / "automations"
    original = (folder / MORNING / "automation.toml").read_text(encoding="utf-8")
    existing = tomllib.loads(original)
    thread = existing["target_thread_id"]
    dbfile = root / "sqlite" / "codex.db"
    if not dbfile.is_file():
        raise RuntimeError("本机尚无日报定时任务数据库。")
    db = sqlite3.connect(dbfile, timeout=10)
    db.row_factory = sqlite3.Row
    now = datetime.now(SHANGHAI)
    ms = int(now.timestamp() * 1000)
    try:
        with db:
            db.execute("BEGIN IMMEDIATE")
            seed = db.execute(
                "SELECT * FROM automations WHERE id=? AND kind='heartbeat'", (MORNING,)
            ).fetchone()
            if not seed or seed["target_thread_id"] != thread:
                raise RuntimeError("请先核对现有日报教练会话。")
            for uid, hour, name in ((MORNING, 9, "健身教练日报与周报"), (NIGHT, 21, "健身教练睡前复盘")):
                path = folder / uid / "automation.toml"
                raw = path.read_text(encoding="utf-8") if path.exists() else original
                current = db.execute("SELECT * FROM automations WHERE id=?", (uid,)).fetchone()
                if current and current["target_thread_id"] != thread:
                    raise RuntimeError("已有同名任务指向其他会话。")
                attrs = dict(
                    id=uid,
                    name=name,
                    prompt=PROMPTS[uid],
                    status="ACTIVE",
                    rrule=f"FREQ=DAILY;INTERVAL=1;BYHOUR={hour};BYMINUTE=0",
                    updated_at=ms,
                    target_thread_id=thread,
                )
                if not current:
                    attrs["created_at"] = ms
                for k, v in attrs.items():
                    rendered = json.dumps(v, ensure_ascii=False)
                    raw, n = re.subn(r"(?m)^" + k + r"\s*=.*$", lambda _: k + " = " + rendered, raw)
                    if not n:
                        raw += "\n" + k + " = " + rendered + "\n"
                assert tomllib.loads(raw)["target_thread_id"] == thread
                row = dict(current or seed)
                row.update(attrs)
                next_time = now.replace(hour=hour, minute=0, second=0, microsecond=0)
                if next_time <= now:
                    next_time += timedelta(days=1)
                nominal = int(next_time.timestamp() * 1000)
                if not current or current["next_run_nominal_at"] != nominal:
                    row.update(next_run_nominal_at=nominal, next_run_at=nominal)
                if not current:
                    row["last_run_at"] = None
                if current:
                    fields = [k for k in row if k != "id" and row[k] != current[k]]
                    if fields:
                        db.execute(
                            "UPDATE automations SET " + ",".join(k + "=?" for k in fields) + " WHERE id=?",
                            [row[k] for k in fields] + [uid],
                        )
                else:
                    db.execute(
                        "INSERT INTO automations ("
                        + ",".join(row)
                        + ") VALUES ("
                        + ",".join("?" for k in row)
                        + ")",
                        list(row.values()),
                    )
                save_text(path, raw)
                print(name, next_time.isoformat(), row["status"])
    finally:
        db.close()


if __name__ == "__main__":
    main()
