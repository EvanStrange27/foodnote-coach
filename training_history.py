"""逐日保存训记完整响应。每次查询独立提交，重启时从缺口继续。"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date, datetime, timedelta
import json
from threading import local

from health_sync import finite, parse_time
from review import train_query
from xunji import Client, SHANGHAI, XunjiError, day_now, encode, open_store

DEFAULT_START = date(2018, 1, 1)


def schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS history_days (
        owner TEXT, day TEXT, fetched TEXT NOT NULL, sessions INTEGER NOT NULL,
        truncated INTEGER NOT NULL, error TEXT, PRIMARY KEY(owner, day))""")


def mark(client, day, data):
    trains = data.get("trains")
    if not isinstance(trains, list) or data.get("datestr", day.isoformat()) != day.isoformat():
        raise XunjiError("训记未返回所查日期的训练列表。")
    truncated = bool(
        data.get("truncated")
        or any(t.get("truncated") or any(m.get("truncated") for m in t.get("movements", [])) for t in trains)
    )
    query = encode(train_query(day, True))
    owner = client.owner("training")
    with client.db:
        row = client.db.execute(
            "SELECT fetched,result FROM snapshots WHERE owner=? AND action='training' AND query=? AND valid=1",
            (owner, query),
        ).fetchone()
        if row and json.loads(row[1]) == data:
            client.db.execute(
                "INSERT OR REPLACE INTO history_days VALUES(?,?,?,?,?,NULL)",
                (owner, day.isoformat(), row[0], len(trains), int(truncated)),
            )


def earliest(db, requested):
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='health_days'").fetchone():
        row = db.execute(
            "SELECT min(day) FROM health_days WHERE json_array_length(body,'$.workouts')>0"
        ).fetchone()
        if row and row[0]:
            requested = min(requested, date.fromisoformat(row[0]))
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='workout_archive'").fetchone():
        row = db.execute("SELECT min(day) FROM workout_archive WHERE body IS NOT NULL").fetchone()
        if row and row[0]:
            requested = min(requested, date.fromisoformat(row[0]))
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='exported_workouts'").fetchone():
        row = db.execute("""SELECT min(e.day) FROM exported_workouts e WHERE NOT EXISTS (
            SELECT 1 FROM workout_archive w WHERE w.id=e.live_id AND w.body IS NULL)""").fetchone()
        if row and row[0]:
            requested = min(requested, date.fromisoformat(row[0]))
    return requested


def backfill(client, start=DEFAULT_START, end=None, *, workers=3, progress=None, retry_partial=False):
    db = client.db
    schema(db)
    start, end = earliest(db, start), end or day_now()
    if start > end or end > day_now() or not 1 <= workers <= 6:
        raise ValueError("请选择有效的历史区间和 1 至 6 个读取线程。")
    owner = client.owner("training")
    known = {
        d
        for (d,) in db.execute(
            """SELECT day FROM history_days h WHERE owner=? AND error IS NULL
        AND (truncated=0 OR ?=0) AND substr(fetched,1,10)>day
        AND EXISTS(SELECT 1 FROM snapshots s WHERE s.owner=h.owner AND s.action='training'
        AND s.query=json_object('datestr',h.day,'include_full_data',json('true'),'schema_version','train_open_api_v2') AND s.valid=1)""",
            (owner, int(retry_partial)),
        )
    }
    missing = [
        end - timedelta(days=n)
        for n in range((end - start).days + 1)
        if (end - timedelta(days=n)).isoformat() not in known
    ]
    scope = local()

    def fetch(d):
        with closing(open_store()) as connection:
            if not hasattr(scope, "client"):
                scope.client = Client(client.keys, None)
            worker = scope.client
            worker.db = connection
            try:
                result = worker.read(
                    "training", train_query(d, True), refresh=(d == day_now() or retry_partial)
                )
                mark(worker, d, result)
                return True
            except XunjiError as exc:
                with connection:
                    connection.execute(
                        """INSERT INTO history_days VALUES(?,?,?,0,0,?)
                        ON CONFLICT(owner,day) DO UPDATE SET error=excluded.error""",
                        (owner, d.isoformat(), datetime.now(SHANGHAI).isoformat(), str(exc)),
                    )
                if any(s in str(exc).lower() for s in ("apikey", "vip", "401", "403")):
                    raise
                return False

    with ThreadPoolExecutor(max_workers=workers) as executor:
        for i in range(0, len(missing), 32):
            batch = missing[i : i + 32]
            ok = sum(executor.map(fetch, batch))
            if progress:
                progress(f"{batch[0]} 至 {batch[-1]}，已读取 {ok}/{len(batch)} 天")
            if not ok and len(batch) >= workers:
                raise XunjiError("本批日期全部读取失败，已保存断点和错误，可恢复后续跑。")
    return status(client, start, end)


def status(client, start=DEFAULT_START, end=None):
    db = client.db
    schema(db)
    start, end = earliest(db, start), end or day_now()
    params = client.owner("training"), start.isoformat(), end.isoformat()
    clause = " FROM history_days WHERE owner=? AND day BETWEEN ? AND ?"
    days, sessions, first, last = db.execute(
        """SELECT count(*),coalesce(sum(sessions),0),
        min(CASE WHEN sessions>0 THEN day END),max(CASE WHEN sessions>0 THEN day END)"""
        + clause
        + " AND error IS NULL",
        params,
    ).fetchone()
    pending = [
        dict(day=d, error=e or "接口截断")
        for d, e in db.execute(
            "SELECT day,error" + clause + " AND (error IS NOT NULL OR truncated=1) ORDER BY day", params
        )
    ]
    return {
        "from": params[1],
        "through": params[2],
        "checked_days": days,
        "unverified_days": (end - start).days + 1 - days,
        "sessions": sessions,
        "first_session": first,
        "last_session": last,
        "gaps": pending,
    }


def sessions(client, start, end):
    """读取帐户内、日期区间中的完整响应，轻量快照只作缺少完整快照时的后备。"""
    rows = client.db.execute(
        """SELECT json_extract(query,'$.datestr'),result FROM snapshots
        WHERE owner=? AND action='training' AND valid=1 AND json_extract(query,'$.datestr') BETWEEN ? AND ?
        ORDER BY json_extract(query,'$.datestr'),json_extract(query,'$.include_full_data') DESC""",
        (client.owner("training"), str(start), str(end)),
    )
    result = {}
    for key, raw in rows:
        if key not in result:
            result[key] = json.loads(raw).get("trains", [])
    return result


def health_coverage(client, start, end):
    from health_sync import merged_workouts

    db = client.db
    health = {}
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='health_days'").fetchone():
        records = db.execute(
            """SELECT day,json_extract(body,'$.workouts') FROM health_days
                                WHERE day BETWEEN ? AND ? AND json_array_length(body,'$.workouts')>0""",
            (str(start), str(end)),
        )
        health = {d: {"workouts": json.loads(body)} for d, body in records}
    merged_workouts(db, health, start, end)
    days = sorted(d for d, value in health.items() if value.get("workouts"))
    count = sum(len(health[d]["workouts"]) for d in days)
    trains = sessions(client, days[0], days[-1]) if days else {}
    paired = [matches(health[d]["workouts"], trains.get(d, [])) for d in days]
    matched = sum(len(result) for result in paired)
    return {
        "summaries": count,
        "first_workout": days[0] if days else None,
        "last_workout": days[-1] if days else None,
        "matched_summaries": matched,
        "matched_xunji_sessions": sum(len(set(result.values())) for result in paired),
        "additional_summaries": count - matched,
    }


def matches(workouts, trains):
    """同一次训记训练可含多个手表片段；每个健康 UUID 只分配给重合度最高的一堂。"""
    linked = {}
    for w in workouts:
        ws, we = (parse_time(w[k]).timestamp() * 1000 for k in ("start", "end"))
        same_source = "训记" in w["source"] or "xunji" in w["source"].lower()
        candidates = []
        cardio = next(
            (label for label in ("步行", "跑步", "游泳", "骑行") if label in w.get("type", "")), None
        )
        for n, t in enumerate(trains):
            if cardio:
                names = [t.get("title") or ""] + [m.get("name", "") for m in t.get("movements", [])]
                has_strength = any(
                    s.get("done") and s.get("reps") for m in t.get("movements", []) for s in m.get("sets", [])
                )
                if has_strength and not any(cardio in name for name in names):
                    continue
            a, b = t.get("start"), t.get("end")
            if not (finite(a) and finite(b) and b > a and we > ws):
                continue
            overlap = max(0, min(b, we) - max(a, ws))
            coverage = overlap / max(b - a, we - ws)
            fragment = overlap / (we - ws)
            if coverage >= 0.6 or same_source and we - ws <= b - a and fragment >= 0.5:
                candidates.append((coverage, fragment, n))
        if candidates:
            linked[w["id"]] = max(candidates)[2]
    return linked
