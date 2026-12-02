"""训练模版的双端确认。只有当日已发布日报中的处方可生成写入回执。"""

from datetime import date, datetime
from copy import deepcopy
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
import re
from time import time
from urllib.request import Request, build_opener
from uuid import uuid4

from coach_reports import REPORT_DIR, content, read_report
from training_cycle import REST, validate
from xunji import PRIVATE, SHANGHAI, NoRedirect, XunjiError, XunjiRejected, encode


def catalog_names():
    from coach_reports import save_text

    path = PRIVATE / "official-movement-names.json"
    cache = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    if time() - cache.get("fetched", 0) > 7 * 86400:
        url = "https://raw.githubusercontent.com/Foveluy/Xunji-movements/HEAD/README.md"
        try:
            request = Request(url, headers={"User-Agent": "BodyCoach-movement-names"})
            with build_opener(NoRedirect()).open(request, timeout=7) as response:
                raw = response.read(2_000_000).decode("utf-8-sig")
            names = re.findall(r"(?m)^\|\s*\d+\s*\|\s*([^|\r\n]+?)\s*\|\s*$", raw)
            if not names:
                raise ValueError("无法识别动作表")
            cache = {"fetched": time(), "names": names}
            save_text(path, encode(cache))
        except (OSError, ValueError):
            if not cache.get("names"):
                raise XunjiError("官方中文动作表暂不可读，请稍后再核对模版。") from None
    return set(cache["names"])


def schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS template_drafts(
        id TEXT PRIMARY KEY, owner TEXT, day TEXT, signature TEXT, preview TEXT,
        payload TEXT, state TEXT, receipt TEXT, touched REAL NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS template_bindings(
        owner TEXT, split TEXT, template_id TEXT, PRIMARY KEY(owner,split))""")


def movelist(plan):
    result = []
    for m in plan["moves"]:

        def group(weight, reps):
            return {
                "weight": weight,
                "unit": "kg" if m["unit"] == "自重" else m["unit"],
                "reps": reps,
                **({"selfWeight": True} if m["unit"] == "自重" else {}),
            }

        sets = [{**group(s["weight"], s["reps"]), "setType": "热"} for s in m.get("warmup", [])]
        sets += [group(m["weight"], m["reps"]) for _ in range(m["sets"])]
        move = {"name": m["name"], "sets": sets, "restTime": m["rest"], "warn_restTime": 60}
        if m.get("increment") and not m.get("assistance") and m["unit"] != "自重":
            floor = m.get("floor", m["reps"])
            move["progression"] = {
                "start_reps": floor,
                "target_reps": m.get("upper", m["reps"]),
                "reps_increment": 1,
                "weight_increment": m["increment"],
                "reset_reps": floor,
            }
        result.append(move)
    return result


def current(day, folder, now):
    if day != now.date() or now.hour < 9:
        raise XunjiError("晚间为预览。请在训练当日 09:00 的正式日报发布后确认。")
    doc = content(read_report("daily", day, folder)) or {}
    p = doc.get("plan")
    if not p or p.get("split") == REST:
        raise XunjiError("当天日报没有待导入的训练课。")
    return validate(p, day)


def signatures(plan):
    return sha256(encode([plan["day"], plan["split"], movelist(plan)]).encode()).hexdigest()


def remote_id(item):
    return str(item.get("template_id") or item.get("unique_id") or item.get("id") or "")


def movements(template):
    items = template.get("movements") or template.get("movement") or []
    if isinstance(items, str):
        try:
            items = json.loads(items)
        except ValueError:
            return []
    if isinstance(items, dict):
        items = items.get("movements") or items.get("movement") or []
    return items if isinstance(items, list) else []


def state(row):
    return {
        "id": row["id"],
        "state": row["state"],
        "summary": json.loads(row["preview"]),
        "receipt": json.loads(row["receipt"]) if row["receipt"] else None,
    }


def applied_id(receipt):
    applied = receipt.get("response", {}).get("applied") or []
    return remote_id(applied[0]) if len(applied) == 1 else ""


def native_prescription(expected, templates):
    """Use only exercise keys returned by Xunji for this owner's named exercises."""
    lookup = {}
    for template in templates:
        for move in movements(template):
            if isinstance(move, dict) and move.get("label") and move.get("key") and not move.get("superset"):
                lookup.setdefault(move["label"], {})[move["key"]] = move
    native, rules = [], {}
    for move in expected:
        candidates = lookup.get(move["name"], {})
        if len(candidates) != 1:
            return None
        key, prototype = next(iter(candidates.items()))
        item = {field: prototype[field] for field in ("key", "label", "type", "exetype", "cardio", "isTimer")
                if field in prototype}
        sets = []
        for group in move["sets"]:
            reps = str(group["reps"])
            sets.append({**group, "weight": str(group["weight"]), "reps": reps,
                         "repRange": {"min": reps, "max": reps}, "done": False, "time": 0})
        item.update(sets=sets, restTime=move["restTime"], warn_restTime=move["warn_restTime"],
                    doneMap={}, doneNumber=0, doneVolume=0, open=False)
        native.append(item)
        if prog := move.get("progression"):
            rules[key] = {camel: prog[snake] for snake, camel in (
                ("start_reps", "startReps"), ("target_reps", "targetReps"), ("reps_increment", "repsIncrement"),
                ("weight_increment", "weightIncrement"), ("reset_reps", "resetReps"))}
    return {"movement": native, "rules": rules}


def prepare(client, day, folder=REPORT_DIR, now=None):
    now = now or datetime.now(SHANGHAI)
    p = current(day, folder, now)
    owner = client.owner("templates")
    signature = signatures(p)
    db = client.db
    schema(db)
    params = (owner, str(day), signature)
    existing = db.execute(
        """SELECT * FROM template_drafts WHERE owner=? AND day=? AND signature=? AND
        state IN ('done','accepted','sending','unknown') ORDER BY touched DESC LIMIT 1""",
        params,
    ).fetchone()
    if existing:
        return verify(client, existing) if existing["state"] == "accepted" else state(existing)
    catalog = client.read("templates", {})
    if catalog.get("folder_deleted"):
        raise XunjiError("Agent 模版文件夹已删除，请先确认是否在训记重新创建。")
    templates = catalog["templates"]
    versions = catalog["template_versions"]
    link = db.execute(
        "SELECT template_id FROM template_bindings WHERE owner=? AND split=?", (owner, p["split"])
    ).fetchone()
    key = link[0] if link else None
    name = "教练" + p["split"] + "日"
    if not key:
        # Old releases saved the mutation receipt before checking warm-up types.
        for prior in db.execute("SELECT receipt,preview FROM template_drafts WHERE owner=? AND receipt IS NOT NULL ORDER BY touched DESC", (owner,)):
            if json.loads(prior["preview"]).get("name") == name:
                key = applied_id(json.loads(prior["receipt"]))
                if key:
                    break
    existing = next((t for t in templates if key and remote_id(t) == key), None)
    if key and existing is None:
        raise XunjiError("之前的教练模版已被移出或删除，请在教练对话中核对。")
    if not key and any(t.get("name") == name for t in templates):
        raise XunjiError("文件夹已有同名个人模版，请先在训记核对名称。")
    if not existing and len(versions) >= min(14, catalog.get("limits", {}).get("templates_per_folder", 14)):
        raise XunjiError("Agent 文件夹已满，请核对要腾出的模版。")
    unknown = {m["name"] for m in p["moves"]} - catalog_names()
    if unknown:
        raise XunjiError("请先核实训记官方中文动作名：" + "、".join(sorted(unknown)))
    expected = movelist(p)
    upsert = {"name": name, **(native_prescription(expected, templates) or {"movements": expected})}
    if existing:
        upsert.update(template_id=key, base_version=versions[key])
    else:
        upsert["client_id"] = "bodycoach-" + {"推": "push", "拉": "pull", "腿": "legs"}[p["split"]]
    identity = sha256(encode([owner, signature, upsert]).encode()).hexdigest()
    summary = {
        "day": str(day),
        "name": name,
        "operation": "更新" if existing else "新建",
        "split": p["split"],
        "moves": p["moves"],
        "base_version": upsert.get("base_version"),
        "previous": existing,
        "previous_summary": [
            str(m.get("name") or m.get("label") or "动作")
            + "　"
            + "、".join(
                str(s.get("weight", "")) + " " + str(s.get("unit", "")) + " × " + str(s.get("reps", ""))
                for s in m.get("sets", [])
                if isinstance(s, dict)
            )
            for m in movements(existing or {})
            if isinstance(m, dict)
        ],
    }
    payload = {"confirmed": True, "mutation_id": uuid4().hex, "upserts": [upsert], "deletes": []}
    with db:
        db.execute(
            "INSERT OR IGNORE INTO template_drafts VALUES(?,?,?,?,?,?,'ready',NULL,?)",
            (identity, *params, encode(summary), encode(payload), now.timestamp()),
        )
    return state(db.execute("SELECT * FROM template_drafts WHERE id=?", (identity,)).fetchone())


def number(value):
    try:
        parsed = Decimal(str(value))
        return parsed if parsed.is_finite() else None
    except InvalidOperation:
        return None


def compare_moves(expected, actual):
    differences = []
    rest_differences = []
    corrected = deepcopy(actual)
    repairable = True

    def diff(where, field, want, got):
        differences.append(f"{where} · {field}：预览 {want}，训记 {got}。")

    if len(expected) != len(actual):
        diff("整堂课", "动作数", len(expected), len(actual))
        repairable = False
    for index, want in enumerate(expected):
        name = want["name"]
        saved = corrected[index] if index < len(corrected) and isinstance(corrected[index], dict) else {}
        label = saved.get("label") or saved.get("name")
        if label != name:
            diff(f"第 {index+1} 个动作", "名称", name, label or "未返回")
            repairable = False
            continue
        groups = saved.get("sets")
        if not isinstance(groups, list) or len(groups) != len(want["sets"]):
            diff(name, "组数", len(want["sets"]), len(groups) if isinstance(groups, list) else "未返回")
            repairable = False
            continue
        for pos, (group, intended) in enumerate(zip(groups, want["sets"]), 1):
            where = f"{name} 第 {pos} 组"
            if not isinstance(group, dict):
                diff(where, "组明细", "重量与次数", "未返回")
                repairable = False
                continue
            for field, title in (("weight", "重量"), ("reps", "次数"), ("unit", "单位")):
                value = group.get(field)
                if field == "weight" and value is None:
                    value = group.get("weight_kg", 0 if intended.get("selfWeight") else None)
                if field == "unit" and value is None and ("weight_kg" in group or intended.get("selfWeight")):
                    value = "kg"
                expected_value = intended[field]
                same = number(value) == number(expected_value) if field != "unit" else str(value).lower() == str(expected_value).lower()
                if not same:
                    diff(where, title, expected_value, value if value is not None else "未返回")
                    repairable = False
            got_type, want_type = group.get("setType") or "普通组", intended.get("setType") or "普通组"
            if got_type != want_type:
                diff(where, "组类型", "热身组" if want_type == "热" else want_type, "热身组" if got_type == "热" else got_type)
                if want_type == "热" and got_type == "普通组":
                    group["setType"] = "热"
                else:
                    repairable = False
        for field, title in (("restTime", "工作组休息"), ("warn_restTime", "热身组休息")):
            if field == "warn_restTime" and not any(g.get("setType") == "热" for g in want["sets"]):
                continue
            if number(saved.get(field)) != number(want[field]):
                reported = f"{saved[field]} 秒" if saved.get(field) is not None else "未返回"
                rest_differences.append(f"{name} · {title}：预览 {want[field]} 秒，训记 {reported}。")
                saved[field] = want[field]
    differences.extend(rest_differences)
    return differences, corrected if differences and repairable else None


def verify(client, row):
    db = client.db
    receipt = json.loads(row["receipt"])
    preview = json.loads(row["preview"])
    catalog = client.read("templates", {})
    sent = json.loads(row["payload"])["upserts"][0]
    key = str(sent.get("template_id") or applied_id(receipt) or "")
    matches = [t for t in catalog["templates"] if (remote_id(t) == key if key else t.get("name") == preview["name"])]
    if len(matches) != 1 or not remote_id(matches[0]):
        raise XunjiError(f"训记已接受写入，当前文件夹内未能唯一定位「{preview['name']}」的回执模版。")
    item = matches[0]
    key = remote_id(item)
    version = catalog["template_versions"].get(key)
    if version is None:
        raise XunjiError("训记已接受写入，正在等待模版版本回执。")
    differences, corrected = compare_moves(movelist(preview), movements(item))
    if item.get("name") != preview["name"]:
        differences.insert(0, f"模版名：预览 {preview['name']}，训记 {item.get('name')}。")
        corrected = None
    receipt.update(template_id=key, version=version, verified=not differences, differences=differences)
    receipt.pop("repair_id", None)
    with db:
        if corrected and not preview.get("repair") and all(m.get("key") for m in corrected):
            up = {"template_id": key, "base_version": version, "name": item["name"], "movement": corrected,
                  "rules": item.get("rules", {})}
            repair_id = sha256(encode([row["id"], "repair", up]).encode()).hexdigest()
            body = {"confirmed": True, "mutation_id": uuid4().hex, "upserts": [up], "deletes": []}
            summary = dict(preview, operation="修正", repair=True, base_version=version, previous_summary=differences)
            db.execute("INSERT OR IGNORE INTO template_drafts VALUES(?,?,?,?,?,?,'ready',NULL,?)",
                       (repair_id, row["owner"], row["day"], row["signature"], encode(summary), encode(body), time()))
            receipt["repair_id"] = repair_id
        db.execute("INSERT OR REPLACE INTO template_bindings VALUES(?,?,?)", (row["owner"], preview["split"], key))
        db.execute("UPDATE template_drafts SET state=?,receipt=? WHERE id=?",
                   ("accepted" if differences else "done", encode(receipt), row["id"]))
    return state(db.execute("SELECT * FROM template_drafts WHERE id=?", (row["id"],)).fetchone())


def commit(client, uid, confirmed, folder=REPORT_DIR, now=None):
    if confirmed is not True:
        raise XunjiError("需要本人确认刚预览的模版变更。")
    db = client.db
    schema(db)
    now = now or datetime.now(SHANGHAI)
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT * FROM template_drafts WHERE id=? AND owner=?", (uid, client.owner("templates"))
        ).fetchone()
        if not row:
            raise XunjiError("找不到此帐户的训练草稿。")
        if row["state"] == "done":
            return state(row)
        if row["state"] != "accepted":
            plan = current(date.fromisoformat(row["day"]), folder, now)
            if signatures(plan) != row["signature"]:
                raise XunjiError("日报训练安排已经更新，请查看新摘要后确认。")
            if row["state"] == "conflict":
                raise XunjiError("训记模版已更改。请重新预览最新模版与拟写内容。")
            if row["state"] == "sending" and now.timestamp() - row["touched"] < 90:
                return state(row)
            db.execute(
                "UPDATE template_drafts SET state='sending', touched=? WHERE id=?", (now.timestamp(), uid)
            )
    if row["state"] != "accepted":
        try:
            result = client.post("save_template", json.loads(row["payload"]))
        except XunjiRejected as exc:
            with db:
                db.execute(
                    "UPDATE template_drafts SET state=? WHERE id=?",
                    ("conflict" if "version" in str(exc).lower() else "ready", uid),
                )
            raise
        except XunjiError:
            with db:
                db.execute("UPDATE template_drafts SET state='unknown' WHERE id=?", (uid,))
            raise
        with db:
            db.execute(
                "UPDATE template_drafts SET state='accepted',receipt=? WHERE id=?",
                (encode({"response": result, "verified": False}), uid),
            )
        row = db.execute("SELECT * FROM template_drafts WHERE id=?", (uid,)).fetchone()
    return verify(client, row)
