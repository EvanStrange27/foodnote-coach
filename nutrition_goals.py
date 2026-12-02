"""训记逐日营养目标、体重变更后的复查与有记录摄入量的对照。"""

from datetime import datetime, timedelta
import json
import math
from statistics import mean

from xunji import SHANGHAI, XunjiError, day_now

NUTRIENTS = {
    "energy": ("热量", "kcal", "totalCal"),
    "protein": ("蛋白质", "g", "totalProtein"),
    "carb": ("碳水", "g", "totalCarb"),
    "fat": ("脂肪", "g", "totalFat"),
    "water": ("饮水", "mL", "totalWater"),
}


def numeric(value):
    if isinstance(value, bool):
        return None
    try:
        val = float(value)
        return val if math.isfinite(val) and val >= 0 else None
    except (ValueError, TypeError, OverflowError):
        return None


def recorded_food(meal, food):
    item = {"meal": meal, **{key: food.get(key) for key in ("name", "amount", "unit")}}
    grams = numeric(item["amount"])
    values = food.get("ntr")
    if item["unit"] in ("g", "克") and grams is not None and isinstance(values, dict):
        item["portion"] = {
            key: round(grams * value / 100, 2)
            for key in ("carb", "protein", "fat")
            if (value := numeric(values.get(key))) is not None
        }
    return item


def evening_foods(items):
    from entries import MEAL_NAMES

    def label(item):
        meal = MEAL_NAMES.get(item.get("meal"), "")
        amount = numeric(item.get("amount"))
        portion = f"（{amount:g} {item['unit']}）" if amount is not None and item.get("unit") else ""
        name = str(item["name"])
        if meal and name[:1].isascii():
            name = " " + name
        return f"{meal}的{name}{portion}" if meal else name + portion

    named = [i for i in items if i.get("name")]
    if not named:
        return ""
    examples = []
    for key in ("carb", "protein"):
        highest = max(named, key=lambda i: (i.get("portion") or {}).get(key, 0))
        value = (highest.get("portion") or {}).get(key, 0)
        if value > 0:
            examples.append(f"{label(highest)}提供约 {value:.1f} g {NUTRIENTS[key][0]}")
    if examples:
        return "。".join(examples) + "。"
    by_meal = {}
    for item in named:
        by_meal.setdefault(item.get("meal"), item)
    return "今天吃过" + "、".join(label(i) for i in list(by_meal.values())[:3]) + "。"


def evening_suggestions(data, items=()):
    states = {r["key"]: r.get("status") for r in data.get("rows", [])}
    energy = states.get("energy")
    low = {key for key in ("carb", "protein", "fat") if states.get(key) == "低于范围"}
    if not data.get("items") or not energy:
        advice = [
            "现有数据不足以估算今晚要补多少。晚餐还没吃，可以按平常饭量搭配米饭、鱼或豆腐和一份蔬菜。吃过晚餐就按饥饿感决定是否加餐。"
        ]
    elif data.get("coverage") == "partial" and energy == "低于范围":
        advice = [
            "已登记食物只占当天的一部分。把你实际吃过的那顿也考虑进去，若晚间还饿，可以选一小份燕麦或一杯原味酸奶。"
        ]
    elif energy == "低于范围":
        if {"carb", "protein"} <= low:
            snack = "干燕麦约 30 g，加一杯约 200 mL 的牛奶或无糖豆浆"
        elif "carb" in low:
            snack = "一根香蕉，或用水煮约 30 g 干燕麦"
        elif "protein" in low:
            snack = "约 150 g 原味高蛋白酸奶，或在还没吃的晚餐配约 100 g 豆腐"
        elif "fat" in low:
            snack = "一小把原味坚果，约 15 g"
        else:
            snack = "按平常饭量添半碗主食，或把一小份酸奶留作加餐"
        advice = [
            f"今天热量偏低。如果晚间还有食欲，可以选{snack}。已经饱了就休息，明天把一份加餐安排在两顿正餐之间。"
        ]
    else:
        advice = [
            "今天热量已进入目标范围，晚餐后若觉得饱，可以直接休息。"
            if energy == "达到范围"
            else "今天的热量已高于目标范围。今晚按饥饿感进食，明天照常吃三餐。"
        ]
    if data.get("items") and low:
        choices = {
            "carb": "用一小碗熟米饭或粿条作主食",
            "protein": "配一掌心鱼肉或一份豆腐",
            "fat": "搭配一小把原味坚果",
        }
        for key, endings in (
            ("carb", ("米饭", "炒饭", "面条", "粿条", "馒头", "红薯")),
            ("protein", ("鸡胸肉", "牛肉", "豆腐", "鱼肉", "虾仁")),
        ):
            familiar = next((i["name"] for i in items if (i.get("name") or "").endswith(endings)), None)
            if familiar:
                choices[key] = (
                    f"选你今天吃过的{familiar}作主食" if key == "carb" else f"配一份你今天吃过的{familiar}"
                )
        adjustments = "，".join(choice for key, choice in choices.items() if key in low)
        advice.append(f"明天可在一顿正餐里{adjustments}，按当天的热量目标调配整餐份量。")
    elif energy in ("达到范围", "高于范围"):
        advice.append("明天早餐可照常吃一碗燕麦配牛奶或豆浆和一份水果，午餐再按明天的目标安排主食份量。")
    if states.get("water") == "低于范围":
        advice.append("饮水还低于目标。今晚口渴时小口喝，明天在早餐、午餐和训练时把水杯放在手边，分几次喝。")
    return advice


def limits(entry):
    foods = entry.get("foods")
    source = foods.get("limits") if isinstance(foods, dict) else None
    if not isinstance(source, dict):
        return {}
    fields = {}
    for key in ("protein", "carb", "fat", "water"):
        raw = source.get(key)
        if key == "water" and isinstance(raw, dict):
            raw = raw.get("limit")
        value = numeric(raw)
        if value:
            fields[key] = value
    return fields


def schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS food_goals(
        owner TEXT, day TEXT, nutrient TEXT, single_day INTEGER, value REAL NOT NULL, fetched TEXT NOT NULL,
        PRIMARY KEY(owner,day,nutrient,single_day))""")
    db.execute("CREATE TABLE IF NOT EXISTS food_goal_migrations(owner TEXT PRIMARY KEY)")
    db.execute("CREATE TABLE IF NOT EXISTS food_goal_refresh(day TEXT PRIMARY KEY, changed TEXT NOT NULL)")


def remember(db, owner, query, result, fetched):
    schema(db)
    first, last = query.get("start_date"), query.get("end_date")
    if not first or not last or not isinstance(result, dict):
        return
    for entry in result.get("days") or []:
        if not isinstance(entry, dict):
            continue
        key = entry.get("datestr") or entry.get("date")
        if not isinstance(key, str) or not first <= key <= last:
            continue
        db.executemany(
            """INSERT INTO food_goals VALUES(?,?,?,?,?,?) ON CONFLICT(owner,day,nutrient,single_day)
            DO UPDATE SET value=excluded.value,fetched=excluded.fetched WHERE excluded.fetched>=food_goals.fetched""",
            ((owner, key, k, int(first == last), v, fetched) for k, v in limits(entry).items()),
        )


def history(db, owner, end):
    schema(db)
    with db:
        if not db.execute("SELECT 1 FROM food_goal_migrations WHERE owner=?", (owner,)).fetchone():
            for query, raw, fetched in db.execute(
                "SELECT query,result,fetched FROM snapshots WHERE owner=? AND action='food'", (owner,)
            ):
                remember(db, owner, json.loads(query), json.loads(raw), fetched)
            db.execute("INSERT OR IGNORE INTO food_goal_migrations VALUES(?)", (owner,))
    return list(
        db.execute(
            """SELECT day,nutrient,value,fetched,single_day FROM food_goals
        WHERE owner=? AND day<=? ORDER BY day,single_day,fetched""",
            (owner, str(end)),
        )
    )


def comparison(rows, day, foods, coverage, current=None, stale=False):
    day = str(day)
    targets = {}
    for source, key, value, stamp, single in rows:
        if source <= day:
            targets[key] = dict(
                value=value,
                source=source,
                fetched=stamp,
                single=bool(single),
                fallback=source != day or stale or (current is not None and key not in current),
            )
    if all(k in targets for k in ("protein", "carb", "fat")):
        macros = [targets[k] for k in ("protein", "carb", "fat")]
        targets["energy"] = dict(
            value=sum(a["value"] * factor for a, factor in zip(macros, (4, 4, 9))),
            source=" / ".join(sorted({a["source"] for a in macros})),
            fetched=max(a["fetched"] for a in macros),
            single=all(a["single"] for a in macros),
            fallback=any(a["fallback"] for a in macros),
        )
    rows_out = []
    for key, (name, unit, field) in NUTRIENTS.items():
        goal = targets.get(key)
        actual = numeric((foods.get("totals") or {}).get(field))
        if not foods.get("items") and key != "water" and not actual:
            actual = None
        row = dict(key=key, name=name, unit=unit, actual=actual, goal=goal)
        if actual is not None and goal:
            target = goal["value"]
            pct = actual / target * 100
            low, high = (100, math.inf) if key == "water" else ((95, 105) if key == "energy" else (90, 110))
            row.update(
                percent=round(pct, 1),
                delta=round(actual - target, 2),
                status="低于范围" if pct < low - 1e-8 else "高于范围" if pct > high + 1e-8 else "达到范围",
            )
        rows_out.append(row)
    return dict(day=day, coverage=coverage, items=len(foods.get("items") or []), rows=rows_out)


def request_refresh(db, day):
    schema(db)
    db.execute(
        "INSERT OR REPLACE INTO food_goal_refresh VALUES(?,?)", (str(day), datetime.now(SHANGHAI).isoformat())
    )


def observe_weight(db, source, measured, kg):
    value = numeric(kg)
    if not value or not isinstance(measured, str) or measured > str(day_now()):
        return
    db.execute(
        "CREATE TABLE IF NOT EXISTS goal_weight_observations(source TEXT PRIMARY KEY, day TEXT, kg REAL)"
    )
    prior = db.execute("SELECT day,kg FROM goal_weight_observations WHERE source=?", (source,)).fetchone()
    if prior and (measured < prior[0] or (measured == prior[0] and value == prior[1])):
        return
    db.execute("INSERT OR REPLACE INTO goal_weight_observations VALUES(?,?,?)", (source, measured, value))
    request_refresh(db, day_now())


def pending_refresh(db, day):
    schema(db)
    if day == day_now():
        row = db.execute("SELECT max(changed) FROM food_goal_refresh WHERE day<=?", (str(day),)).fetchone()
    else:
        row = db.execute("SELECT changed FROM food_goal_refresh WHERE day=?", (str(day),)).fetchone()
    return row[0] if row else None


def acknowledge(db, day, stamp):
    if stamp:
        with db:
            db.execute("DELETE FROM food_goal_refresh WHERE day<=? AND changed<=?", (str(day), stamp))


def refresh_target(client, day):
    from review import food_query

    stamp = pending_refresh(client.db, day)
    if not stamp:
        return
    try:
        response = client.read("food", food_query(day, day), refresh=True)
    except XunjiError:
        return
    if any(len(limits(e)) == 4 for e in response.get("days", []) if e.get("datestr") == str(day)):
        acknowledge(client.db, day, stamp)


def morning_history(day, comparisons):
    prior = [comparisons.get(str(day - timedelta(days=n))) for n in range(1, 8)]
    logged = [entry for entry in prior if entry and entry["items"]]
    complete = [entry for entry in logged if entry["coverage"] == "complete"]
    note = f"过去七天有 {len(logged)} 天登记餐食，其中 {len(complete)} 天由你确认记全。"
    vals = [s["rows"][0]["actual"] for s in complete if s["rows"][0]["actual"] is not None]
    if vals:
        note += f"记全日平均摄入 {mean(vals):,.0f} kcal。"
    if logged:
        latest = logged[0]
        cal, protein, carbs = latest["rows"][:3]
        if all(r["actual"] is not None for r in (cal, protein, carbs)):
            note += f"最近的 {latest['day'][5:]} 已登记 {cal['actual']:,.0f} kcal、蛋白质 {protein['actual']:.1f} g、碳水 {carbs['actual']:.1f} g。"
    if complete:
        below = sum(s["rows"][0].get("status") == "低于范围" for s in complete)
        checked = sum("status" in s["rows"][0] for s in complete)
        if checked:
            note += f"能与当日目标核对的 {checked} 个完整日中，有 {below} 天热量低于目标范围。"
    return note
