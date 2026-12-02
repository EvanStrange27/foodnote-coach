"""给教练对话准备可溯源的资料。训练、饮食和身体接口均为查询。"""

from datetime import datetime, timedelta
import json

from coach_reports import content, published, read_report
from training_cycle import feedback, next_split_plan, prescription
from training_history import matches, sessions, status as history_status
from health_sync import compare_nutrition
from review import describe_sets, food_query, meal_items, plan_list, plan_query, train_query, weight_query
from xunji import PRIVATE, SHANGHAI, XunjiError, day_now, encode


def coverage_schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS meal_coverage
                  (day TEXT PRIMARY KEY, status TEXT NOT NULL)""")


def set_coverage(db, day, status):
    with db:
        coverage_schema(db)
        db.execute("INSERT OR REPLACE INTO meal_coverage VALUES (?,?)", (day.isoformat(), status))


def briefing(client, day, refresh=False):
    if day > day_now():
        raise XunjiError("请选择今天或过去的报告日期。")
    db = client.db
    coverage_schema(db)
    start, end = day - timedelta(days=7), day + timedelta(days=6)
    recent = [start + timedelta(days=n) for n in range(8)]
    stamps = {}

    def read(action, query, *, force=False):
        label = action + " " + (query.get("datestr") or query.get("start_date") or query.get("action", ""))
        if "plan_ref" in query:
            label += " " + query["plan_ref"]
        cache = "SELECT result,fetched FROM snapshots WHERE owner=? AND action=? AND query=? AND valid=1"
        try:
            owner = client.owner(action)
        except XunjiError as exc:
            stamps[label] = {"error": str(exc)}
            return {}
        params = (owner, action, encode(query))
        try:
            result = client.read(action, query, refresh=refresh or force)
        except XunjiError as exc:
            row = db.execute(cache, params).fetchone()
            stamps[label] = {"error": str(exc), "cached_at": row["fetched"] if row else None}
            return json.loads(row["result"]) if row else {}
        row = db.execute(cache, params).fetchone()
        stamps[label] = {"as_of": row["fetched"] if row else datetime.now(SHANGHAI).isoformat()}
        return result

    health = {}
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='health_days'").fetchone():
        for key, stamp, value in db.execute(
            "SELECT day,updated,body FROM health_days WHERE day BETWEEN ? AND ? ORDER BY day",
            ((day - timedelta(days=28)).isoformat(), day.isoformat()),
        ):
            snapshot = json.loads(value)
            if key >= (start - timedelta(days=7)).isoformat():
                health[key] = {
                    "updated": stamp,
                    "metrics": snapshot["metrics"],
                    "workouts": snapshot["workouts"],
                }
            elif "weight" in snapshot["metrics"]:
                health[key] = {"updated": stamp, "metrics": {"weight": snapshot["metrics"]["weight"]}}

    from health_sync import merged_workouts

    merged_workouts(db, health, start - timedelta(days=7), day)
    body = read("body", weight_query(day - timedelta(days=28), day))
    from nutrition_goals import (
        acknowledge,
        comparison,
        history,
        limits,
        observe_weight,
        pending_refresh,
        recorded_food,
    )

    weights = [
        r
        for r in (body.get("records") or [])
        if r.get("type") == "weight" and r.get("unit", "kg") == "kg" and r.get("datestr")
    ]
    if weights and day == day_now():
        latest = max(weights, key=lambda r: r["datestr"])
        with db:
            observe_weight(db, "训记/" + client.owner("body"), latest["datestr"], latest.get("value"))
    precise = {}
    stamp = pending_refresh(db, day)
    try:
        precise = read("food", food_query(day, day), force=bool(stamp))
        diet = read("food", food_query(start - timedelta(days=7), day))
    except XunjiError as exc:
        stamps["food " + start.isoformat()] = {"error": str(exc)}
        diet = {}
    food = {}
    coverage = dict(
        db.execute(
            "SELECT day,status FROM meal_coverage WHERE day BETWEEN ? AND ?",
            ((start - timedelta(days=7)).isoformat(), day.isoformat()),
        )
    )
    dates = {e.get("datestr") or e.get("date"): e for e in diet.get("days", [])}
    single = next((e for e in precise.get("days", []) if e.get("datestr") == str(day)), None)
    one_source = stamps.get("food " + str(day), {})
    range_source = stamps.get("food " + str(start - timedelta(days=7)), {})
    single_error = bool(one_source.get("error"))
    single_time = one_source.get("as_of") or one_source.get("cached_at") or ""
    range_time = range_source.get("as_of") or range_source.get("cached_at") or ""
    if single and (str(day) not in dates or single_time >= range_time):
        dates[str(day)] = single
    if single and not single_error and len(limits(single)) == 4:
        acknowledge(db, day, stamp)
    for entry in dates.values():
        key = entry.get("datestr") or entry.get("date")
        items = meal_items(entry)
        food[key] = {
            "items": [recorded_food(meal, f) for meal, f in items],
            "totals": entry.get("totals") or {},
        }
        if items:
            food[key]["source_check"] = compare_nutrition(
                food[key]["totals"], health.get(key, {}).get("metrics", {})
            )

    try:
        goal_history = history(db, client.owner("food"), day)
    except XunjiError:
        goal_history = []
    nutrition = {}
    for n in range(15):
        d = day - timedelta(days=n)
        k = str(d)
        nutrition[k] = comparison(
            goal_history,
            d,
            food.get(k, {}),
            coverage.get(k, "unknown"),
            limits(single or {}) if d == day else None,
            stale=(d == day and single_error),
        )

    training = {}
    for d in recent:
        query = train_query(d, True)
        data = read("training", query)
        if "trains" not in data:
            data = read("training", train_query(d))
        elif data.get("include_full_data") is True:
            from training_history import mark, schema

            schema(db)
            mark(client, d, data)
        if "trains" in data:
            training[d.isoformat()] = [
                {
                    "title": t.get("title"),
                    "start": t.get("start"),
                    "end": t.get("end"),
                    "sets": [describe_sets(m) for m in t.get("movements") or []],
                    "truncated": bool(
                        data.get("truncated")
                        or t.get("truncated")
                        or any(m.get("truncated") for m in t.get("movements") or [])
                    ),
                }
                for t in data["trains"]
            ]
    plans = []
    for plan in read("plans", plan_list()).get("plans", []):
        ref = plan.get("plan_ref")
        if not ref or plan.get("status") not in (None, "active"):
            continue
        days = read("plans", plan_query(ref, day, end)).get("days")
        plans.append({"name": plan.get("title"), "ref": ref, "days": days})

    def article(kind, d):
        r = read_report(kind, d)
        return {"version": r["version"], "content": content(r)} if r else None

    previous = {}
    for d, kind in published():
        if d < day and kind not in previous:
            previous[kind] = article(kind, d)
        if len(previous) == 3:
            break
    profile = PRIVATE / "profile.json"
    prefs = json.loads(profile.read_text(encoding="utf-8")) if profile.exists() else {}
    program = prefs.get("coaching", {}).get("program")
    archive = sessions(client, start - timedelta(days=7), day)
    paired = {}
    for key, record in health.items():
        workouts = record.get("workouts", [])
        linked = matches(workouts, archive.get(key, []))
        if workouts:
            paired[key] = {
                "matched": list(linked),
                "matched_sessions": len(set(linked.values())),
                "additional": [w for w in workouts if w["id"] not in linked],
            }
    tomorrow_plan = prescription(client, program, day + timedelta(days=1)) if program else None
    return {
        "day": day.isoformat(),
        "cutoff": datetime.now(SHANGHAI).isoformat(timespec="seconds"),
        "feedback": feedback(client, day),
        "prior_feedback": feedback(client, day - timedelta(days=1)),
        "archive": history_status(client),
        "health_workout_matches": paired,
        "cycle_today": prescription(client, program, day) if program else None,
        "cycle_tomorrow": tomorrow_plan,
        "cycle_next_same": next_split_plan(client, program, day, tomorrow_plan, draft=True)
        if program
        else None,
        "weekly_due": day.weekday() == 6,
        "window": [start.isoformat(), (day - timedelta(days=1)).isoformat()],
        "profile": prefs,
        "weights": body.get("records"),
        "training": training,
        "food": food,
        "nutrition": nutrition,
        "meal_coverage": coverage,
        "health": health,
        "plans": plans,
        "sources": stamps,
        "published": {k: article(k, day) for k in ("daily", "nightly", "weekly")},
        "previous": previous,
    }
