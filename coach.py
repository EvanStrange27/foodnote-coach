"""个人身体管理项目的命令行入口。运行 python coach.py --help 查看操作。"""

import argparse
from contextlib import closing
from datetime import date
import json
from pathlib import Path
import sqlite3
import sys
import food_labels
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from apple_health import health_sources
from coach_reports import TITLES, read_report, report_path, save_text
from health_sync import compare_nutrition
from entries import BODY_TYPES, body_draft, commit, food_draft, get_draft, search_food
from review import food_query, number, plan_list, plan_query, required_list, train_query, weekly
from xunji import Client, PRIVATE, XunjiError, day_now, guide_path, open_store, read_keys


def show(value):
    print(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False))


def interval(parser):
    parser.add_argument("start", type=date.fromisoformat, help="起始日 YYYY-MM-DD")
    parser.add_argument("end", type=date.fromisoformat, help="截止日（含）")


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    cmd = p.add_subparsers(dest="command", required=True)
    setup = cmd.add_parser("use-guide", help="登记本机训记指南的位置")
    setup.add_argument("path", type=Path)
    cmd.add_parser("bark-test", help="向已配置的 Bark 设备发送一条食记测试通知")
    profile = cmd.add_parser("profile", help="设置自报身高和目标体重，仅保存在本地")
    profile.add_argument("--height-cm", type=float, required=True)
    profile.add_argument("--target-kg", type=float, required=True)
    week = cmd.add_parser("week", help="生成近 7 天训练饮食及 28 天体重周报")
    week.add_argument("--end", type=date.fromisoformat, default=day_now())
    brief = cmd.add_parser("briefing", help="读取指定报告日的教练资料、来源时间与已发布报告")
    brief.add_argument("day", nargs="?", type=date.fromisoformat, default=day_now())
    brief.add_argument("--refresh", action="store_true", help="重新查询训记")
    view = cmd.add_parser("report", help="查看正式报告及其内容版本")
    put = cmd.add_parser("publish-report", help="发布或修订本机教练报告")
    for sub in (view, put):
        sub.add_argument("kind", choices=tuple(TITLES))
        sub.add_argument("day", type=date.fromisoformat)
    put.add_argument("--base", required=True, help="首次用 new，修订用读到的版本")
    put.add_argument("--cutoff", required=True, help="briefing 返回的带时区数据截止时间")
    put.add_argument("--file", type=Path, help="UTF-8 正文；省略时读取标准输入")
    hist = cmd.add_parser("training-history", help="导入或查看训记历史训练")
    hist.add_argument("operation", choices=("import", "status"))
    hist.add_argument("--since", type=date.fromisoformat, default=date(2018, 1, 1))
    hist.add_argument("--through", type=date.fromisoformat, default=day_now())
    hist.add_argument("--workers", type=int, default=3)
    hist.add_argument("--retry-partial", action="store_true")
    hist.add_argument(
        "--health-export", type=Path, help="import 时一并导入 Apple 健康运动 XML/ZIP，按最早实绩扩展起点"
    )
    feedback = cmd.add_parser("training-feedback", help="记录该训练日反馈并立即修订睡前预览和已发布早报")
    feedback.add_argument("day", type=date.fromisoformat)
    feedback.add_argument("note")
    feedback.add_argument("--completed", choices=("推", "拉", "腿", "休息"))
    feedback.add_argument("--pending", action="store_true", help="训练仍在进行")
    feedback.add_argument("--plan-file", type=Path, help="教练按反馈调整的次日处方 JSON")
    feedback.add_argument("--next-split-file", type=Path, help="下一个实际同课型的完整预览 JSON")
    feedback.add_argument("--event", help="同一条反馈的稳定编号")
    prep = cmd.add_parser("plan-draft", help="预览当天正式日报的训记模版变更")
    prep.add_argument("day", type=date.fromisoformat, nargs="?", default=day_now())
    apply_plan = cmd.add_parser("confirm-plan", help="提交本人已确认的原模版草稿")
    apply_plan.add_argument("id")
    apply_plan.add_argument("--confirmed", action="store_true", required=True)
    cmd.add_parser("migrate-reports", help="将已有正式报告转换为 HTML")
    cmd.add_parser("restyle-reports", help="用当前 HTML 样式重新发布并保留原资料截止时间")
    coverage = cmd.add_parser("meal-coverage", help="保存本人说明的全天饮食记录完整性")
    coverage.add_argument("day", type=date.fromisoformat)
    coverage.add_argument("status", choices=("complete", "partial", "unknown"))
    health = cmd.add_parser("health-sources", help="离线检查 Apple 健康 XML/ZIP 里的数据来源")
    health.add_argument("path", type=Path)
    interval(health)
    receiver = cmd.add_parser("health-serve", help="在局域网接收 iPhone 的健康摘要")
    receiver.add_argument("--host", help="本机 Wi-Fi 或以太网 IPv4")
    receiver.add_argument("--port", type=int, default=47321)
    receiver.add_argument("--pair", action="store_true", help="生成十分钟有效的本地配对二维码")
    catalog = cmd.add_parser("catalog", help="查询正在使用的官方计划、Agent 模版和饮食模板")
    plan = cmd.add_parser("plan", help="查询某个官方计划的日程和目标组")
    plan.add_argument("ref", help="从 catalog 读取的 plan_ref")
    interval(plan)
    train = cmd.add_parser("training", help="查看某日训练明细")
    train.add_argument("day", nargs="?", type=date.fromisoformat, default=day_now(), help="默认今天")
    train.add_argument("--full", action="store_true", help="包含 RPE、未完成组、心率摘要等")
    meals = cmd.add_parser("meals", help="查看指定时间内的原始饮食记录")
    interval(meals)
    audit = cmd.add_parser("meal-sync", help="核对训记和已配对 iPhone 的同日营养合计")
    audit.add_argument("day", nargs="?", type=date.fromisoformat, default=day_now())
    for sub in (week, plan, catalog, train, meals, audit):
        sub.add_argument("--refresh", action="store_true", help="重新从训记获取")
    find = cmd.add_parser("find-food", help="搜索训记官方食物和每 100 g 营养")
    find.add_argument("keyword")
    body = cmd.add_parser("body-draft", help="为一项实际测量生成训记 dry-run 和本地草稿")
    body.add_argument("day", type=date.fromisoformat)
    body.add_argument("kind", choices=tuple(BODY_TYPES))
    body.add_argument("value", type=float)
    labels = cmd.add_parser("labels", help="查询已同步的包装营养表、份量单位和裁图")
    labels.add_argument("query", nargs="?", default="", help="名称、口味或标签 ID")
    food = cmd.add_parser("food-draft", help="用官方食物或包装标签生成本地餐食草稿")
    food.add_argument("day", type=date.fromisoformat)
    food.add_argument("meal", help="训记餐次，如 lunch")
    food.add_argument("keyword", nargs="?", help="查找该食物时用的关键词")
    food.add_argument("food_id", nargs="?", help="find-food 返回的 id")
    food.add_argument("grams", nargs="?", type=float)
    food.add_argument("--label", nargs=3, action="append", default=[], metavar=("标签ID","数量","单位"))
    food.add_argument("--also", nargs=3, action="append", default=[], metavar=("搜索词", "食物ID", "克数"),
                      help="同一餐的另一项食物，可重复使用；整餐生成一份草稿")
    cmd.add_parser("draft", help="查看草稿、状态和回执").add_argument("id")
    submit = cmd.add_parser("commit", help="提交用户已确认的原草稿")
    submit.add_argument("id")
    submit.add_argument("--confirmed", action="store_true", required=True, help="用户已确认该草稿中的具体变更")
    return p


def catalog_data(client, refresh):
    plans = client.read("plans", plan_list(), refresh=refresh)
    folder = client.read("templates", {})
    meals = client.read("food_templates", {}, refresh=refresh)
    return {"官方计划": required_list(plans, "plans"),
            "Agent文件夹": folder.get("folder"), "文件夹已删除": folder.get("folder_deleted"),
            "Agent模版": required_list(folder, "templates"), "容量限制": folder.get("limits"),
            "饮食模板": required_list(meals, "templates")}


def main(args):
    cmd = args.command
    if cmd == "bark-test":
        from coach_push import test_bark

        test_bark()
        show({"状态": "Bark 已受理测试通知", "分组": "foodnote"})
        return
    if cmd == "use-guide":
        path = args.path.resolve(strict=True)
        keys = read_keys(path)
        save_text(PRIVATE / "guide-path.txt", str(path))
        print("已登记指南路径。识别到的权限：" + "、".join(keys))
        return
    if cmd == "profile":
        if any(number(v) is None or v <= 0 for v in (args.height_cm, args.target_kg)):
            raise XunjiError("身高和目标体重应为正数。")
        path = PRIVATE / "profile.json"
        profile = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        profile.update(height_cm=args.height_cm, target_kg=args.target_kg)
        save_text(path, json.dumps(profile, ensure_ascii=False, indent=2) + "\n")
        print("已保存到本地档案。")
        return
    if cmd == "health-sources":
        print(health_sources(args.path, args.start, args.end))
        return
    if cmd == "health-serve":
        from health_receiver import serve
        serve(args.host, args.port, args.pair)
        return
    with closing(open_store()) as db:
        if cmd == "meal-coverage":
            from coaching import set_coverage
            set_coverage(db, args.day, args.status)
            show({"day": args.day.isoformat(), "coverage": args.status})
            return
        if cmd == "report":
            from coach_reports import content
            r=read_report(args.kind,args.day)
            show({"version":r["version"],"content":content(r),"path":str(report_path(args.kind,args.day))} if r else None)
            return
        if cmd == "restyle-reports":
            from coach_reports import restyle
            show(restyle(db))
            return
        if cmd == "migrate-reports":
            from coach_reports import migrate
            show(migrate(db))
            return
        if cmd == "labels":
            food_labels.schema(db)
            show(food_labels.search(db, args.query))
            return
        c = Client(read_keys(guide_path()), db)
        if cmd == "training-history":
            from training_history import backfill, health_coverage, status

            if args.operation == "import":
                from apple_health import import_workouts

                exported = import_workouts(db, args.health_export) if args.health_export else None
                result = backfill(
                    c,
                    args.since,
                    args.through,
                    workers=args.workers,
                    retry_partial=args.retry_partial,
                    progress=lambda line: print(line, file=sys.stderr, flush=True),
                )
                if exported is not None:
                    result["health_export"] = exported
            elif args.health_export:
                raise XunjiError("读取健康导出时请使用 training-history import。")
            else:
                result = status(c, args.since, args.through)
            result["apple_health"] = health_coverage(c, result["from"], result["through"])
            show(result)
        elif cmd == "plan-draft":
            from training_templates import prepare

            show(prepare(c, args.day))
        elif cmd == "confirm-plan":
            from training_templates import commit as confirm

            show(confirm(c, args.id, args.confirmed))
        elif cmd == "training-feedback":
            from coaching import briefing
            from training_cycle import store_feedback
            from coach_editions import revise_feedback

            if args.day > day_now():
                raise XunjiError("请指定实际训练日。")
            override = json.loads(args.plan_file.read_text(encoding="utf-8-sig")) if args.plan_file else None
            same = json.loads(args.next_split_file.read_text(encoding="utf-8-sig")) if args.next_split_file else None
            store_feedback(c, args.day, args.note, args.completed, override, args.pending, args.event, same)
            data = briefing(c, args.day, True)
            results = revise_feedback(c, args.day, data, day_now(), lambda d: briefing(c, d))
            receipts = [
                {
                    "day": r["day"],
                    "kind": r["kind"],
                    "version": r["version"],
                    "path": str(report_path(r["kind"], date.fromisoformat(r["day"]))),
                }
                for r in results
            ]
            show(receipts or {"day": str(args.day), "status": "已收到反馈，21:00 出睡前报告时使用。"})
        elif cmd == "publish-report":
            from coaching import briefing
            from coach_editions import publish_edition

            raw = args.file.read_text(encoding="utf-8-sig") if args.file else sys.stdin.read()
            editorial = json.loads(raw) if raw.strip() else {}
            if not isinstance(editorial, dict):
                raise XunjiError("请提供含 headline、lead 和 sections 的教练评语 JSON。")
            data = briefing(c, args.day)
            from datetime import datetime

            cutoff = datetime.fromisoformat(args.cutoff)
            if cutoff.utcoffset() is None:
                raise XunjiError("需要带时区的截止时间。")
            fetched = [source.get("as_of") or source.get("cached_at") for source in data["sources"].values()]
            fetched.extend(row.get("updated") for row in data["health"].values())
            data["cutoff"] = max(
                [cutoff] + [datetime.fromisoformat(stamp) for stamp in fetched if stamp]
            ).isoformat()
            r = publish_edition(c, args.kind, args.day, data, editorial, args.base)
            show(
                {
                    "path": str(report_path(args.kind, args.day)),
                    "version": r["version"],
                    "updated": r["updated"],
                }
            )
        elif cmd == "briefing":
            from coaching import briefing

            show(briefing(c, args.day, args.refresh))
        elif cmd == "week":
            report = weekly(c, args.end, args.refresh)
            from coach_reports import text_document
            from report_view import render
            from datetime import datetime
            from xunji import SHANGHAI

            path = PRIVATE / "reports" / f"周报-{args.end.isoformat()}.html"
            save_text(
                path,
                render(
                    "weekly",
                    args.end,
                    datetime.now(SHANGHAI).strftime("%Y-%m-%d %H:%M"),
                    text_document(report),
                ),
            )
            print(report, end="")
            print(f"\n已保存至 {path}")
        elif cmd == "training":
            show(c.read("training", train_query(args.day, args.full), refresh=args.refresh))
        elif cmd == "meals":
            if args.start > args.end:
                raise XunjiError("起始日期应早于或等于截止日期。")
            show(c.read("food", food_query(args.start, args.end), refresh=args.refresh))
        elif cmd == "meal-sync":
            day = args.day.isoformat()
            data = c.read("food", food_query(args.day, args.day), refresh=args.refresh)
            info = next((item for item in required_list(data, "days")
                         if (item.get("datestr") or item.get("date")) == day), {})
            exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='health_days'").fetchone()
            row = db.execute("SELECT updated,body FROM health_days WHERE day=?", (day,)).fetchone() if exists else None
            metrics = json.loads(row["body"])["metrics"] if row else {}
            show({"日期": day, "时区": "Asia/Shanghai", "手机快照时间": row["updated"] if row else None,
                  **compare_nutrition(info.get("totals") or {}, metrics)})
        elif cmd == "plan":
            show(c.read("plans", plan_query(args.ref, args.start, args.end), refresh=args.refresh))
        elif cmd == "catalog":
            show(catalog_data(c, args.refresh))
        elif cmd == "find-food":
            show(search_food(c, args.keyword))
        elif cmd == "body-draft":
            show(body_draft(c, args.day, args.kind, args.value))
        elif cmd == "food-draft":
            selections = list(args.also)
            if any(x is not None for x in (args.keyword,args.food_id,args.grams)):
                if None in (args.keyword,args.food_id,args.grams):
                    raise XunjiError("官方食物需要搜索词、食物 ID 和克数。")
                selections.insert(0,(args.keyword,args.food_id,args.grams))
            show(food_draft(c, args.day, args.meal, selections, args.label))
        elif cmd == "draft":
            row = get_draft(c, args.id)
            show({"状态": row["state"], "草稿": row["id"], "变更": json.loads(row["preview"]),
                  "回执": json.loads(row["result"]) if row["result"] else None})
        elif cmd == "commit":
            show(commit(c, args.id))
            sys.stdout.flush()
            from nutrition_goals import refresh_target
            refresh_target(c, day_now())


if __name__ == "__main__":
    try:
        main(parser().parse_args())
    except (XunjiError, OSError, sqlite3.Error, ValueError, ParseError, BadZipFile) as exc:
        sys.exit(str(exc))
