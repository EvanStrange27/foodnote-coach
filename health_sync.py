"""配对 iPhone 的每日健康摘要和训练摘要，仅落在本机 SQLite。"""

from datetime import date, datetime
from hashlib import sha256
from ipaddress import IPv4Address, ip_network
import json
from math import isfinite
from uuid import UUID

from xunji import SHANGHAI, encode


METRICS = {
    "water": ("饮水", "mL"), "energy": ("膳食能量", "kcal"), "protein": ("蛋白质", "g"),
    "fat": ("脂肪", "g"), "carbs": ("碳水", "g"), "fiber": ("纤维", "g"), "sodium": ("钠", "mg"),
    "weight": ("体重", "kg"), "steps": ("步数", "步"), "active": ("活动能量", "kcal"),
    "sleep": ("睡眠", "分钟"),
}
LAN = tuple(map(ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
                             "169.254.0.0/16", "127.0.0.0/8", "100.64.0.0/10")))


def lan_address(text):
    ip = IPv4Address(text)
    if not any(ip in net for net in LAN):
        raise ValueError("请选择本机的局域网或 Tailscale IPv4 地址。")
    return str(ip)


def schema(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS health_device (
            slot INTEGER PRIMARY KEY CHECK (slot=1), token_hash TEXT NOT NULL, revision INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS health_days (
            day TEXT PRIMARY KEY, body TEXT NOT NULL, updated TEXT NOT NULL);
    """)


def workout_schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS workout_archive(id TEXT PRIMARY KEY,day TEXT,body TEXT)""")
    db.execute("""CREATE TABLE IF NOT EXISTS workout_checkpoints(device TEXT PRIMARY KEY,revision INTEGER)""")
    db.execute("CREATE INDEX IF NOT EXISTS workouts_by_day ON workout_archive(day)")
    db.execute("""CREATE TABLE IF NOT EXISTS exported_workouts (
               fingerprint TEXT PRIMARY KEY, day TEXT NOT NULL, body TEXT NOT NULL, live_id TEXT)""")
    db.execute("CREATE INDEX IF NOT EXISTS exported_workouts_by_day ON exported_workouts(day)")


def workout_key(workout):
    source = workout["source"].partition(" · ")[0].strip().casefold()
    return encode(
        [source, int(parse_time(workout["start"]).timestamp()), int(parse_time(workout["end"]).timestamp())]
    )


def link_exported(db, workouts):
    if db.execute("SELECT 1 FROM exported_workouts LIMIT 1").fetchone():
        db.executemany(
            "UPDATE exported_workouts SET live_id=? WHERE fingerprint=?",
            ((str(UUID(w["id"])), workout_key(w)) for w in workouts),
        )


def receive_workouts(db, device, doc):
    workout_schema(db)
    revision = doc["revision"]
    upserts, deleted = doc["workouts"], doc["deleted"]
    if (
        type(revision) is not int
        or revision <= 0
        or not isinstance(upserts, list)
        or not isinstance(deleted, list)
        or len(upserts) + len(deleted) > 1500
    ):
        raise ValueError("训练同步批次有误。")
    grouped = {}
    for w in upserts:
        day = parse_time(w["start"]).astimezone(SHANGHAI).date().isoformat()
        validate_day({"day": day, "metrics": {}, "workouts": [w]})
        grouped[str(UUID(w["id"]))] = (day, encode(w))
    tombstones = {str(UUID(k)) for k in deleted}
    with db:
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("SELECT 1 FROM health_device WHERE token_hash=?", (device,)).fetchone():
            raise PermissionError
        last = db.execute("SELECT revision FROM workout_checkpoints WHERE device=?", (device,)).fetchone()
        prior = last[0] if last else 0
        if revision <= prior:
            return {"revision": revision}
        if revision != prior + 1:
            raise ValueError("训练摘要版本不连续。")
        db.executemany(
            "INSERT OR REPLACE INTO workout_archive VALUES(?,?,?)", [(k, *v) for k, v in grouped.items()]
        )
        link_exported(db, upserts)
        db.executemany(
            "INSERT OR REPLACE INTO workout_archive VALUES(?,NULL,NULL)", [(k,) for k in tombstones]
        )
        db.execute("INSERT OR REPLACE INTO workout_checkpoints VALUES(?,?)", (device, revision))
    return {"revision": revision}


def merged_workouts(db, health, start, end):
    workout_schema(db)
    archived_ids = {r[0] for r in db.execute("SELECT id FROM workout_archive")}
    by_day = {
        day: {
            str(UUID(w["id"])): w for w in value.get("workouts", []) if str(UUID(w["id"])) not in archived_ids
        }
        for day, value in health.items()
    }
    for uid, day, body in db.execute(
        "SELECT id,day,body FROM workout_archive WHERE day BETWEEN ? AND ?", (str(start), str(end))
    ):
        by_day.setdefault(day, {})[uid] = json.loads(body)
    for day, body, live_id in db.execute(
        "SELECT day,body,live_id FROM exported_workouts WHERE day BETWEEN ? AND ?", (str(start), str(end))
    ):
        workout = json.loads(body)
        uid = live_id or str(UUID(workout["id"]))
        if uid not in archived_ids:
            by_day.setdefault(day, {}).setdefault(uid, workout)
    for day, items in by_day.items():
        health.setdefault(day, {"metrics": {}})["workouts"] = list(items.values())


def token_hash(token):
    return sha256(token.encode("ascii")).hexdigest()


def finite(value):
    return type(value) in (int, float) and isfinite(value) and value >= 0


def source_name(value):
    return isinstance(value, str) and 0 < len(value) <= 300


def parse_time(text):
    if not isinstance(text, str):
        raise ValueError("缺少带时区的训练时间。")
    result = datetime.fromisoformat(text)
    if result.utcoffset() is None:
        raise ValueError("训练时间须包含时区。")
    return result


def validate_day(item):
    if not isinstance(item, dict) or set(item) != {"day", "metrics", "workouts"}:
        raise ValueError("日期摘要格式有误。")
    day = date.fromisoformat(item["day"])
    if day.isoformat() != item["day"]:
        raise ValueError("日期格式有误。")
    metrics = item["metrics"]
    if not isinstance(metrics, dict) or not set(metrics) <= METRICS.keys():
        raise ValueError("指标名称有误。")
    for metric in metrics.values():
        if (not isinstance(metric, dict) or set(metric) != {"value", "source"}
                or not finite(metric["value"]) or not source_name(metric["source"])):
            raise ValueError("指标的数值或来源有误。")
    workouts = item["workouts"]
    if not isinstance(workouts, list) or len(workouts) > 256:
        raise ValueError("训练摘要格式有误。")
    seen = set()
    for w in workouts:
        required = {"id", "type", "start", "end", "minutes", "source"}
        if not isinstance(w, dict) or not required <= w.keys() <= required | {"avgHR", "maxHR"}:
            raise ValueError("训练字段有误。")
        uid = UUID(w["id"])
        start, end = parse_time(w["start"]), parse_time(w["end"])
        if (uid in seen or start.astimezone(SHANGHAI).date() != day or end < start
                or not source_name(w["source"]) or not source_name(w["type"]) or not finite(w["minutes"])
                or any(not finite(w[k]) for k in ("avgHR", "maxHR") if k in w)):
            raise ValueError("训练摘要的日期、来源或数值有误。")
        seen.add(uid)


def apply_batch(db, digest, payload):
    if not isinstance(payload, dict) or set(payload) != {"revision", "timezone", "days"}:
        raise ValueError("同步格式有误。")
    revision, days = payload["revision"], payload["days"]
    if (payload["timezone"] != "Asia/Shanghai" or type(revision) is not int or not 0 < revision < 2**63
            or not isinstance(days, list) or not 1 <= len(days) <= 31):
        raise ValueError("时区、版本或日期数有误。")
    for item in days:
        validate_day(item)
    if len({item["day"] for item in days}) != len(days):
        raise ValueError("同批日期重复。")
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT revision FROM health_device WHERE slot=1 AND token_hash=?", (digest,)).fetchone()
        if row is None:
            raise PermissionError("请重新配对。")
        previous = row[0]
        if revision <= previous:
            return {"revision": previous}
        if revision != previous + 1:
            raise ValueError("请先重传尚未确认的批次。")
        stamp = datetime.now(SHANGHAI).isoformat()
        db.executemany("INSERT OR REPLACE INTO health_days VALUES(?,?,?)",
                       ((item["day"], encode(item), stamp) for item in days))
        measured = [i for i in days if (i["metrics"].get("weight") or {}).get("value")]
        if measured:
            from nutrition_goals import observe_weight
            latest = max(measured, key=lambda i:i["day"])
            observe_weight(db, "Apple 健康", latest["day"], latest["metrics"]["weight"]["value"])
        workout_schema(db)
        link_exported(db, (w for item in days for w in item["workouts"]))
        db.execute("UPDATE health_device SET revision=? WHERE slot=1", (revision,))
    return {"revision": revision}


def compare_nutrition(totals, metrics):
    """比较同一日期的训记来源，保留食物库能量和按宏量折算的能量。"""
    keys = {"energy": "totalCal", "protein": "totalProtein", "fat": "totalFat", "carbs": "totalCarb"}
    reference = {k: totals.get(field) for k, field in keys.items()}
    observed = {}
    for k in keys:
        item = metrics.get(k, {})
        source = item.get("source", "").lower()
        if "训记" in source or "xunji" in source:
            observed[k] = item.get("value")
    macro_keys = ("protein", "fat", "carbs")
    available = all(finite(reference[k]) and finite(observed.get(k)) for k in macro_keys)
    macros_match = all(abs(observed[k] - reference[k]) <= 0.055 for k in macro_keys) if available else None
    converted = None
    if all(finite(reference[k]) for k in macro_keys):
        converted = 4 * (reference["protein"] + reference["carbs"]) + 9 * reference["fat"]
    energy = observed.get("energy")
    energy_basis = None
    if finite(energy):
        if finite(reference["energy"]) and abs(energy - reference["energy"]) <= 0.15:
            energy_basis = "与训记食物库合计吻合"
        elif converted is not None and abs(energy - converted) <= 0.15:
            energy_basis = "与按当日蛋白质、碳水每克 4 kcal 和脂肪每克 9 kcal 的折算值吻合"
        else:
            energy_basis = "数值待核对"
    return {"训记日合计": reference, "Apple健康中的训记来源": observed, "三大营养素吻合": macros_match,
            "按宏量折算kcal": round(converted, 3) if converted is not None else None, "能量核对": energy_basis}


def paired_week(db, start, end, training, food_totals=None):
    exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='health_days'").fetchone()
    if not exists:
        return []
    rows = db.execute("SELECT day,body FROM health_days WHERE day BETWEEN ? AND ? ORDER BY day",
                      (start.isoformat(), end.isoformat())).fetchall()
    if not rows:
        return []
    lines = ["", "## iPhone 的 Apple 健康摘要", "", "以下为手机上可读取的指标。训记仍提供餐食、饮水和力量训练的登记明细。"]
    for day, body in rows:
        doc = json.loads(body)
        metrics = doc["metrics"]
        lines += ["", f"### {day}", ""]
        macros = [k for k in ("energy", "protein", "fat", "carbs") if k in metrics]
        unlogged = (food_totals is not None and day not in food_totals and macros
                    and all(metrics[k]["value"] == 0 for k in macros))
        if unlogged:
            sources = "、".join(sorted({metrics[k]["source"] for k in macros}))
            lines.append(f"健康中的膳食指标均显示零值（{sources}），当天缺少已登记的食物，实际摄入未知。")
        if day in (food_totals or {}):
            checked = compare_nutrition(food_totals[day], metrics)
            if checked["三大营养素吻合"]:
                lines.append("Apple 健康的训记来源与训记当天的蛋白质、脂肪和碳水合计吻合。")
                if checked["能量核对"]:
                    lines.append(f"膳食能量{checked['能量核对']}。")
        if lines[-1]:
            lines.append("")
        for key, (label, unit) in METRICS.items():
            if key in metrics and not (unlogged and key in macros):
                v = metrics[key]
                lines.append(f"- {label} {v['value']:g} {unit}（{v['source']}）")
        workouts = doc["workouts"]
        from training_history import matches
        trains=[t for train_day,response in training if train_day.isoformat()==day for t in response.get("trains",[])]
        linked=matches(workouts,trains)
        taken=set(linked)
        for w in workouts:
            if w["id"] in linked:
                t=trains[linked[w["id"]]]
                hr="，".join(label+f" {w[k]:.0f} 次/分" for k,label in (("avgHR","平均心率"),("maxHR","峰值")) if k in w)
                lines.append(f"- 与训记「{t.get('title') or '训练'}」时段吻合：{w['minutes']:.0f} 分钟"+(f"，{hr}" if hr else "")+f"（{w['source']}）")
        if not metrics and not workouts:
            lines.append("手机在这一天没有读到已选数据。")
        for w in workouts:
            if w["id"] not in taken:
                hr = "，".join(f"{label} {w[k]:.0f} 次/分" for k, label in (("avgHR", "平均"), ("maxHR", "峰值")) if k in w)
                lines.append(f"- Apple 健康训练明细 · {w['type']} {w['minutes']:.0f} 分钟"
                             + (f"，{hr}" if hr else "") + f"（{w['source']}；未纳入训记训练次数）")
    return lines
