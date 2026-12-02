"""按完成记录推进推拉腿。训练处方属于本机档案，可由教练按反馈逐次调整。"""

from collections import Counter
from copy import deepcopy
from datetime import date, datetime, timedelta
from hashlib import sha256
import json
import math

from review import describe_sets, number
from training_history import sessions
from xunji import SHANGHAI, XunjiError, encode

SPLITS = ("推", "拉", "腿")
REST = "休息"


def schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS workout_feedback (
        owner TEXT, day TEXT, event TEXT, body TEXT NOT NULL, created TEXT NOT NULL,
        PRIMARY KEY(owner,day,event))""")
    db.execute("""CREATE TABLE IF NOT EXISTS split_previews(owner TEXT, source_day TEXT, split TEXT,
        body TEXT NOT NULL, feedback_version TEXT NOT NULL, PRIMARY KEY(owner, source_day))""")


def feedback(client, day):
    schema(client.db)
    rows = client.db.execute(
        "SELECT body FROM workout_feedback WHERE owner=? AND day=? ORDER BY created,rowid",
        (client.owner("training"), str(day)),
    )
    return [json.loads(r[0]) for r in rows]


def store_feedback(
    client, day, note, completed=None, override=None, pending=False, event=None, next_split=None
):
    if not isinstance(note, str) or not 1 <= len(note.strip()) <= 4000:
        raise XunjiError("请填写当天的训练感受。")
    if completed is not None and completed not in (*SPLITS, REST):
        raise XunjiError("完成状态应为推、拉、腿或休息。")
    if override is not None:
        validate(override, day + timedelta(days=1))
    item = dict(note=note.strip(), completed=completed, override=override, pending=pending)
    if next_split is not None:
        try:
            projected = date.fromisoformat(next_split["day"])
        except (TypeError, ValueError, KeyError):
            raise XunjiError("请提供下次同课型预览的日期。") from None
        if (
            projected <= day
            or next_split.get("split") not in SPLITS
            or (completed and completed != next_split["split"])
        ):
            raise XunjiError("同课型预览应对应今天完成的训练，并安排在今后。")
        item["next_split"] = validate(next_split, projected)
    body = encode(item)
    key = event or sha256(body.encode()).hexdigest()
    schema(client.db)
    params = (client.owner("training"), str(day), key)
    with client.db:
        client.db.execute(
            "INSERT OR IGNORE INTO workout_feedback VALUES (?,?,?,?,?)",
            (*params, body, datetime.now(SHANGHAI).isoformat()),
        )
        row = client.db.execute(
            "SELECT body FROM workout_feedback WHERE owner=? AND day=? AND event=?", params
        ).fetchone()
        if row[0] != body:
            raise XunjiError("该反馈编号已用于另一份内容。")
    return item


def working(move):
    return [s for s in move.get("sets", []) if s.get("done") is True and s.get("setType") != "热"]


def observed(trains, program):
    for t in reversed(trains):
        done = [m["name"] for m in t.get("movements", []) if working(m)]
        if not done:
            continue
        title = t.get("title") or ""
        for split in SPLITS:
            if split in title:
                return split
        scores = Counter(
            {k: len(set(done) & {m["name"] for m in v}) for k, v in program["templates"].items()}
        )
        top = scores.most_common(2)
        if top and top[0][1] >= 2 and (len(top) == 1 or top[0][1] > top[1][1]):
            return top[0][0]
    return None


def calendar(client, program, target, count=1):
    start = date.fromisoformat(program["start"])
    if target < start:
        return []
    history = sessions(client, start, target - timedelta(days=1))
    schema(client.db)
    manual = {}
    for d, body in client.db.execute(
        "SELECT day,body FROM workout_feedback WHERE owner=? AND day>=? AND day<? ORDER BY created,rowid",
        (client.owner("training"), str(start), str(target)),
    ):
        status = json.loads(body).get("completed")
        if status:
            manual[d] = status
    i = 0
    cycle = (*SPLITS, REST)
    day = start
    while day < target:
        key = str(day)
        actual = manual.get(key) or observed(history.get(key, []), program)
        if actual in SPLITS:
            i = SPLITS.index(actual) + 1
        elif i == 3:
            i = 0
        day += timedelta(days=1)
    return [{"day": str(target + timedelta(days=n)), "split": cycle[(i + n) % 4]} for n in range(count)]


def last_performance(history, name):
    for d in reversed(history):
        for t in reversed(history[d]):
            for m in t.get("movements", []):
                if m.get("name") == name and working(m):
                    return d, m
    return None, None


def validate(plan, target):
    if (
        not isinstance(plan, dict)
        or plan.get("day") != str(target)
        or plan.get("split") not in (*SPLITS, REST)
    ):
        raise XunjiError("处方的日期或课型与目标日期不符。")
    moves = plan.get("moves")
    if not isinstance(moves, list) or len(moves) > 15 or (plan["split"] == REST) != (not moves):
        raise XunjiError("每堂课需要 1 至 15 个动作，休息日动作列表应为空。")
    names = set()
    for m in moves:
        if (
            not isinstance(m, dict)
            or not isinstance(m.get("name"), str)
            or not m["name"].strip()
            or m["name"] in names
        ):
            raise XunjiError("请核对训记动作名及重复动作。")
        names.add(m["name"])
        for key, low, high in (("sets", 1, 20), ("reps", 1, 200), ("rest", 1, 3600)):
            if type(m.get(key)) is not int or not low <= m[key] <= high:
                raise XunjiError(f"请核对{m['name']}的组数、次数和组间休息。")
        if (
            m.get("unit") not in ("kg", "lb", "自重")
            or type(m.get("weight")) not in (int, float)
            or not math.isfinite(m["weight"])
            or m["weight"] < 0
        ):
            raise XunjiError("请核对动作的负重和单位。")
        warm = m.get("warmup", [])
        if not isinstance(warm, list) or len(warm) + m["sets"] > 20:
            raise XunjiError("热身和正式组总数超过模版上限。")
        for s in warm:
            if (
                not isinstance(s, dict)
                or type(s.get("weight")) not in (int, float)
                or not math.isfinite(s["weight"])
                or s["weight"] < 0
                or type(s.get("reps")) is not int
                or not 1 <= s["reps"] <= 200
            ):
                raise XunjiError("请核实热身组的重量和次数。")
        if "upper" in m and (type(m["upper"]) is not int or not m["reps"] <= m["upper"] <= 200):
            raise XunjiError("递增目标次数应不低于本次次数。")
        if "floor" in m and (type(m["floor"]) is not int or not 1 <= m["floor"] <= m["reps"]):
            raise XunjiError("加重后重置的次数须在本次目标以内。")
        if "increment" in m and (
            type(m["increment"]) not in (int, float)
            or not math.isfinite(m["increment"])
            or m["increment"] < 0
        ):
            raise XunjiError("请核实器械的最小递增重量。")
    return plan


def cycle_week(start, day):
    return (day - start).days // 7 % 8 + 1


def set_targets(move, actual, last_date, start, target, primary):
    week = cycle_week(start, target)
    light = week >= 7
    strength = week == 6 and primary
    if strength:
        move.update(reps=6, upper=8, floor=5)
    elif light:
        move.update(sets=max(1, move["sets"] - 1), reps=12, upper=20, floor=12)
    else:
        move["floor"] = move["reps"]

    latest = date.fromisoformat(last_date) if last_date else None
    recent = bool(latest and latest >= start)
    prior_light = recent and cycle_week(start, latest) >= 7
    prior_strength = recent and cycle_week(start, latest) == 6 and primary
    groups = working(actual) if actual and recent else []
    comparable = []
    for group in groups:
        load = number(group.get("weight"))
        reps = number(group.get("reps"))
        if move["unit"] == "自重" and (group.get("selfWeight") is True or group.get("unit") == "自重"):
            load = 0
        elif group.get("unit") != move["unit"] or group.get("selfWeight"):
            continue
        if load is not None and reps is not None and reps >= 1:
            comparable.append((load, reps, number(group.get("rpe"))))
    aid = move.get("assistance")
    step = move.get("increment", 0)
    if comparable:
        load = (max if aid else min)(weight for weight, _, _ in comparable)
        move["weight"] = load
    if light and (not prior_light or not comparable):
        if move["unit"] != "自重" and step:
            load = move["weight"]
            move["weight"] = load + step if aid else max(step, load - max(1, round(load * 0.2 / step)) * step)
        return
    if not comparable or light != prior_light or strength != prior_strength:
        return
    reps = [reps for weight, reps, _ in comparable if weight == move["weight"]]
    if len(reps) < move["sets"]:
        return
    minimum = int(min(reps))
    rpe = comparable[-1][2]
    difficulty = actual.get("difficulty")
    controlled = difficulty != "hard" and (
        6 <= rpe <= 8 if rpe is not None else difficulty in ("easy", "normal")
    )
    if minimum >= move["upper"] and controlled and step and not light:
        move["weight"] = max(0, move["weight"] - step) if aid else move["weight"] + step
        move["reps"] = move["floor"]
    else:
        move["reps"] = min(move["upper"], max(move["floor"], minimum + int(controlled)))


def prescription(client, program, target):
    days = calendar(client, program, target)
    if not days:
        return None
    replies = feedback(client, target - timedelta(days=1))
    for reply in reversed(replies):
        if reply.get("override"):
            return validate(deepcopy(reply["override"]), target)
        if reply.get("completed"):
            break
    split = days[0]["split"]
    carried = carried_preview(client, program, target, split)
    if carried:
        return carried
    return session_plan(client, program, target, split, target - timedelta(days=1))


def session_plan(client, program, target, split, as_of):
    start = date.fromisoformat(program["start"])
    week = cycle_week(start, target)
    phase = "增肌" if week <= 5 else ("增力" if week == 6 else "轻负荷恢复")
    plan = {
        "day": str(target),
        "split": split,
        "week": week,
        "phase": phase,
        "moves": [],
        "duration": program.get("duration", "75–90 分钟"),
        "reason": program.get("rest_note", "按循环休息，留出恢复时间。") if split == REST else "",
    }
    if split == REST:
        return plan
    history = sessions(client, "0001-01-01", as_of)
    for index, seed in enumerate(program["templates"][split]):
        m = deepcopy(seed)
        latest, actual = last_performance(history, m["name"])
        m["last"] = (
            latest + " · " + describe_sets({**actual, "sets": working(actual)})
            if actual
            else "本机尚无同动作的已完成工作组"
        )
        set_targets(m, actual, latest, start, target, index == 0)
        if week >= 7:
            m["increment"] = 0
        plan["moves"].append(m)
    return validate(plan, target)


def actual_split(client, program, day):
    latest = next((r["completed"] for r in reversed(feedback(client, day)) if r.get("completed")), None)
    return latest or observed(sessions(client, day, day).get(str(day), []), program)


def next_occurrence(client, program, day, split, tomorrow_plan):
    tomorrow = day + timedelta(days=1)
    start = max(tomorrow, date.fromisoformat(program["start"]))
    course = calendar(client, program, start, 4)
    if start == tomorrow and tomorrow_plan and course[0]["split"] != tomorrow_plan["split"]:
        first = tomorrow_plan["split"]
        cycle = (*SPLITS, REST)
        index = (cycle.index(first) + 1) % 4 if first != REST else cycle.index(course[0]["split"])
        course = [{"day": str(tomorrow), "split": first}] + [
            {"day": str(tomorrow + timedelta(days=i + 1)), "split": cycle[(index + i) % 4]} for i in range(4)
        ]
    return next(date.fromisoformat(r["day"]) for r in course if r["split"] == split)


def feedback_hash(replies):
    return sha256(encode(replies).encode()).hexdigest()


def next_split_plan(client, program, day, tomorrow_plan, custom=None, draft=False):
    replies = feedback(client, day)
    if not draft and (not replies or replies[-1].get("pending")):
        return None
    split = actual_split(client, program, day)
    if split not in SPLITS:
        return None
    target = next_occurrence(client, program, day, split, tomorrow_plan)
    coincides = tomorrow_plan and target == day + timedelta(days=1)
    for reply in reversed(replies):
        if custom or reply.get("next_split"):
            custom = custom or reply["next_split"]
            break
        if reply.get("completed"):
            break
    if coincides:
        dated = next((r for r in reversed(replies) if r.get("override") or r.get("completed")), {})
        if dated.get("override") or not custom:
            return tomorrow_plan
    if custom and custom.get("split") == split:
        plan = validate(dict(deepcopy(custom), day=str(target)), target)
    else:
        plan = session_plan(client, program, target, split, day)
    if not plan.get("reason"):
        plan["reason"] = f"依据 {day} 已完成的{split}日工作组安排。" + (
            "训练反馈：" + replies[-1]["note"] if replies else "等待本人反馈后复核。"
        )
    return plan


def save_split_preview(client, day, plan, version, report_version=None, folder=None):
    schema(client.db)
    owner = client.owner("training")
    with client.db:
        client.db.execute("BEGIN IMMEDIATE")
        if report_version:
            from coach_reports import read_report

            current = read_report("nightly", day, folder)
            if not current or current["version"] != report_version:
                return
        if feedback_hash(feedback(client, day)) != version:
            return
        if plan:
            client.db.execute(
                "INSERT OR REPLACE INTO split_previews VALUES(?,?,?,?,?)",
                (owner, str(day), plan["split"], encode(plan), version),
            )
        else:
            client.db.execute("DELETE FROM split_previews WHERE owner=? AND source_day=?", (owner, str(day)))


def carried_preview(client, program, target, split):
    if split not in SPLITS:
        return None
    schema(client.db)
    owner = client.owner("training")
    row = client.db.execute(
        """SELECT source_day,body,feedback_version FROM split_previews WHERE owner=?
        AND source_day<? AND split=? ORDER BY source_day DESC LIMIT 1""",
        (owner, str(target), split),
    ).fetchone()
    if not row:
        return None
    source = date.fromisoformat(row[0])
    if feedback_hash(feedback(client, source)) != row[2] or actual_split(client, program, source) != split:
        return None
    trained = sessions(client, source + timedelta(days=1), target - timedelta(days=1))
    statuses = {}
    for d, body in client.db.execute(
        "SELECT day,body FROM workout_feedback WHERE owner=? AND day>? AND day<? ORDER BY created,rowid",
        (owner, str(source), str(target)),
    ):
        status = json.loads(body).get("completed")
        if status:
            statuses[d] = status
    if any(
        (statuses.get(d) or observed(trained.get(d, []), program)) == split
        for d in set(trained) | set(statuses)
    ):
        return None
    return validate(dict(json.loads(row[1]), day=str(target), carried_from=str(source)), target)
