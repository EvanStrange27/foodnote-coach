"""在本机按来源检查 Apple 健康导出，无需解压整份文件。"""

from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone
from uuid import NAMESPACE_URL, UUID, uuid5
import json
from pathlib import Path, PurePosixPath
from xml.etree import ElementTree
from zipfile import ZipFile, is_zipfile

from health_sync import link_exported, validate_day, workout_key, workout_schema
from xunji import SHANGHAI, XunjiError, encode


LABELS = {
    "BodyMass": "体重",
    "BodyFatPercentage": "体脂率",
    "HeartRate": "心率",
    "ActiveEnergyBurned": "活动能量",
    "DistanceWalkingRunning": "步行和跑步距离",
    "DistanceCycling": "骑行距离",
    "DistanceSwimming": "游泳距离",
    "DietaryWater": "饮水",
    "DietaryEnergyConsumed": "膳食能量",
    "DietaryProtein": "蛋白质",
    "DietaryCarbohydrates": "碳水化合物",
    "DietaryFatTotal": "总脂肪",
    "DietaryFiber": "膳食纤维",
    "DietarySodium": "钠",
}


@contextmanager
def xml_stream(path):
    path = Path(path)
    if not is_zipfile(path):
        with path.open("rb") as stream:
            yield stream
        return
    with ZipFile(path) as archive:
        names = {"export.xml", "导出.xml", "輸出.xml", "匯出.xml"}
        matches = [
            entry
            for entry in archive.infolist()
            if PurePosixPath(entry.filename).name.casefold() in names
            and "__MACOSX" not in PurePosixPath(entry.filename).parts
        ]
        if len(matches) != 1:
            raise XunjiError("请指定健康导出包里的主 XML 文件。")
        with archive.open(matches[0]) as stream:
            yield stream


def export_time(value):
    stamp = datetime.fromisoformat(value.replace(" +", "+").replace(" -", "-"))
    if stamp.utcoffset() is None:
        raise ValueError("缺少时区")
    return stamp


def exported_workout(node):
    start, end = (export_time(node.attrib[k]) for k in ("startDate", "endDate"))
    kind = node.get("workoutActivityType", "").removeprefix("HKWorkoutActivityType")
    titles = {
        "TraditionalStrengthTraining": "力量训练",
        "FunctionalStrengthTraining": "功能性力量",
        "Walking": "步行",
        "Running": "跑步",
        "Cycling": "骑行",
        "Swimming": "游泳",
    }
    minutes = (end - start).total_seconds() / 60
    factor = {"min": 1, "s": 1 / 60, "h": 60}.get(node.get("durationUnit"))
    if factor and node.get("duration"):
        minutes = float(node.attrib["duration"]) * factor
    w = {
        "type": titles.get(kind, kind or "运动"),
        "minutes": minutes,
        "source": node.attrib["sourceName"],
        "start": start.astimezone(timezone.utc).isoformat(),
        "end": end.astimezone(timezone.utc).isoformat(),
    }
    key = workout_key(w)
    uid = node.get("uuid")
    w["id"] = str(UUID(uid) if uid else uuid5(NAMESPACE_URL, "apple-health-workout:" + key))
    for stat in node.findall("WorkoutStatistics"):
        if stat.get("type") == "HKQuantityTypeIdentifierHeartRate" and stat.get("unit") in (
            "count/min",
            "bpm",
        ):
            for attr, field in (("average", "avgHR"), ("maximum", "maxHR")):
                if attr in stat.attrib:
                    w[field] = float(stat.attrib[attr])
    day = start.astimezone(SHANGHAI).date().isoformat()
    validate_day({"day": day, "metrics": {}, "workouts": [w]})
    return key, (day, encode(w), w["id"] if uid else None)


def import_workouts(db, path):
    """仅保存 Apple 健康导出中的运动，解析完整个文件后一次提交。"""
    rows = {}
    skipped = 0
    with xml_stream(path) as stream:
        events = ElementTree.iterparse(stream, events=("start", "end"))
        _, root = next(events)
        if root.tag != "HealthData":
            raise XunjiError("文件的根元素不是 Apple 健康的 HealthData。")
        depth = 1
        for event, node in events:
            if event == "start":
                depth += 1
                continue
            if depth == 2:
                if node.tag == "Workout":
                    try:
                        key, row = exported_workout(node)
                    except (KeyError, TypeError, ValueError, OverflowError):
                        skipped += 1
                    else:
                        rows[key] = row
                root.remove(node)
                node.clear()
            depth -= 1
    workout_schema(db)
    with db:
        db.executemany(
            """INSERT INTO exported_workouts VALUES (?,?,?,?) ON CONFLICT(fingerprint)
                          DO UPDATE SET day=excluded.day,body=excluded.body,
                          live_id=coalesce(exported_workouts.live_id,excluded.live_id)""",
            ((k, *v) for k, v in rows.items()),
        )
        candidates = db.execute("SELECT body FROM workout_archive WHERE body IS NOT NULL")
        link_exported(db, (json.loads(raw) for (raw,) in candidates))
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='health_days'").fetchone():
            summaries = db.execute("SELECT body FROM health_days")
            link_exported(db, (w for (raw,) in summaries for w in json.loads(raw).get("workouts", [])))
    return {
        "workouts": len(rows),
        "first_day": min((x[0] for x in rows.values()), default=None),
        "invalid": skipped,
    }


def health_sources(path, start, end):
    if start > end:
        raise XunjiError("起始日期应早于或等于截止日期。")
    counts = defaultdict(lambda: [0, 0])
    dates = defaultdict(set)
    skipped = 0
    with xml_stream(path) as stream:
        events = ElementTree.iterparse(stream, events=("start", "end"))
        _, root = next(events)
        if root.tag != "HealthData":
            raise XunjiError("文件的根元素不是 Apple 健康的 HealthData。")
        depth = 1
        for event, node in events:
            if event == "start":
                depth += 1
                continue
            if node.tag == "Record" or (depth == 2 and node.tag == "Workout"):
                kind = node.get("type", "").removeprefix("HKQuantityTypeIdentifier")
                label = "体能训练" if node.tag == "Workout" else ""
                if node.tag == "Record":
                    label = LABELS.get(kind, kind if kind.startswith("Dietary") else "")
                if label:
                    try:
                        stamp = export_time(node.get("startDate", ""))
                        day = stamp.astimezone(SHANGHAI).date()
                    except ValueError:
                        skipped += 1
                    else:
                        if start <= day <= end:
                            key = (label, node.get("sourceName") or "来源未标注")
                            counts[key][0 if depth == 2 else 1] += 1
                            dates[key].add(day)
            if depth == 2:
                root.remove(node)
            node.clear()
            depth -= 1
    lines = [
        f"# Apple 健康数据来源　{start} 至 {end}",
        "",
        "按日期和 XML 来源名称统计，同名设备或应用可能共用一行。食物关联或训练里的内嵌记录单列，可能引用同一独立样本。",
        "",
    ]
    if counts:
        lines += [
            "| 指标 | 来源 | 独立样本 | 内嵌记录 | 有记录的天数 | 最近日期 |",
            "|---|---|---:|---:|---:|---|",
        ]
        for (label, source), (direct, nested) in sorted(counts.items()):
            days = dates[label, source]
            safe_label = source.replace("|", "／").replace("\n", " ")
            lines.append(f"| {label} | {safe_label} | {direct} | {nested} | {len(days)} | {max(days)} |")
    else:
        lines.append("选定时间内没有识别到训练、体重、体脂、心率、能量、距离或营养样本。")
    if skipped:
        lines.extend(["", f"另有 {skipped} 个相关样本的时间或时区无法识别。"])
    return "\n".join(lines)
