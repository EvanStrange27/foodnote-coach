"""身体测量和按克称重的官方食物支持预览后提交。"""

import json
from datetime import datetime
from uuid import uuid4

from review import food_query, meal_items, number, required_list, weight_query
import food_labels
from xunji import SHANGHAI, XunjiError, XunjiRejected, encode


BODY_TYPES = {
    "weight": ("体重", "kg"), "bodyfat": ("体脂率", "%"), "neck": ("脖围", "cm"),
    "chest": ("胸围", "cm"), "weist": ("腰围", "cm"), "shoulder": ("肩宽", "cm"),
    "bot": ("臀围", "cm"), "arm_left": ("左臂围", "cm"), "arm_right": ("右臂围", "cm"),
    "forearm_left": ("左小臂围", "cm"), "forearm_right": ("右小臂围", "cm"),
    "leg_left": ("左腿围", "cm"), "leg_right": ("右腿围", "cm"),
    "cav_left": ("左小腿围", "cm"), "cav_right": ("右小腿围", "cm"),
}


def search_food(client, keyword):
    result = client.read("search", {"keyword": keyword, "limit": 8})
    if isinstance(result.get("foods"), list):
        return result["foods"]
    return [{"id": f[0], "name": f[1], "ntr": {"cal": f[2], "carb": f[3], "fat": f[4], "protein": f[5]},
             "uniquekey": f[7], "units": f[8]} for f in required_list(result, "d")]


def save_draft(client, action, payload, preview):
    draft = payload["client_request_id"]
    with client.db:
        client.db.execute("INSERT INTO drafts VALUES (?,?,?,?,?,'ready',NULL,?)",
                          (draft, client.owner(action), action, encode(payload), encode(preview), datetime.now(SHANGHAI).isoformat()))
    return {"草稿": draft, "状态": "待确认", **preview}


def current_body(client, day, kind):
    q = weight_query(day, day)
    q["types"] = [kind]
    data = client.read("body", q, refresh=True)
    records = required_list(data, "records")
    for record in records:
        if record.get("datestr") == day.isoformat() and record.get("type") == kind:
            value = number(record.get("value"))
            if value is None:
                raise XunjiError("原记录数值无法识别，请先在训记核对。")
            return value
    return None


def body_draft(client, day, kind, value):
    if number(value) is None or value <= 0 or (kind == "bodyfat" and value > 100):
        raise XunjiError("请提供有效的正数测量值。")
    previous = current_body(client, day, kind)
    label, unit = BODY_TYPES[kind]
    payload = {"schema_version": "body_open_api_v1", "client_request_id": uuid4().hex,
               "records": [{"datestr": day.isoformat(), "type": kind, "value": value}]}
    normalized = client.post("save_body", {**payload, "dry_run": True})
    if not isinstance(normalized, dict) or "summary" not in normalized:
        raise XunjiError("预检未返回变更摘要。")
    preview = {"日期": day.isoformat(), "指标": label, "原值": previous, "新值": value, "单位": unit,
               "操作": "新增" if previous is None else "更新当日原记录", "训记预检": normalized["summary"]}
    return save_draft(client, "save_body", payload, preview)


def matched_portion(client, day, meal, keyword, food_id, amount):
    grams = number(amount)
    if grams is None or grams <= 0:
        raise XunjiError("份量应为克数，且大于零。")
    matches = [f for f in search_food(client, keyword) if str(f.get("id")) == food_id]
    if len(matches) != 1 or not matches[0].get("uniquekey"):
        raise XunjiError("请用 find-food 选择该关键词下有唯一标识的官方食物。")
    food = matches[0]
    ntr = food.get("ntr") or {}
    values = {k: number(ntr.get(k)) for k in ("cal", "protein", "fat", "carb")}
    if any(v is None or v < 0 for v in values.values()):
        raise XunjiError("这个食物缺少可核对的每 100 g 营养值。")
    item = {"date": day.isoformat(), "meal_type": meal, "name": food["name"], "amount": grams, "unit": "g",
            "uniquekey": food["uniquekey"], "units": food.get("units") or [], "ntr": ntr}
    portion = {k: v * grams / 100 for k, v in values.items()}
    description = {"食物": food["name"], "克数": grams, "每100克": values,
                   "本份营养": {k: round(v, 2) for k, v in portion.items()}}
    return item, description, portion


MEAL_NAMES = {"breakfast": "早餐", "morning": "早餐", "lunch": "午餐", "noon": "午餐", "night": "晚餐",
              "dinner": "晚餐", "snack": "中午加餐", "morning-added": "早上加餐", "noon-added": "中午加餐",
              "night-added": "晚上加餐", "preworkout": "练前餐", "postworkout": "练后餐"}


def food_draft(client, day, meal, selections, labels=()):
    if meal not in MEAL_NAMES:
        reverse = {name: code for code, name in MEAL_NAMES.items()}
        if meal not in reverse:
            raise XunjiError("请选择有效餐次：" + "、".join(reverse))
        meal = reverse[meal]
    items, descriptions = [], []
    custom = {}
    totals = dict.fromkeys(("cal", "protein", "fat", "carb"), 0.0)
    for keyword, food_id, grams in selections:
        item, description, portion = matched_portion(client, day, meal, keyword, food_id, grams)
        items.append(item)
        descriptions.append(description)
        for key in totals:
            totals[key] += portion[key]
    if labels:
        food_labels.schema(client.db)
    for uid, quantity, unit in labels:
        item, description, portion, food = food_labels.draft_item(client.db, uid, quantity, unit, day, meal)
        custom[str(len(items))] = food
        existing = food_labels.binding(client.db, client.owner("save_food"), food["uniquekey"])
        description["自定义食物"] = "复用已登记条目" if existing else "确认后先创建，再记餐"
        items.append(item)
        descriptions.append(description)
        for key in totals:
            totals[key] += portion[key]
    if not items:
        raise XunjiError("请至少选择一项匹配的食物。")
    payload = {"client_request_id": uuid4().hex, "foods": items}
    preview = {"操作": "新增饮食记录", "日期": day.isoformat(), "餐次": MEAL_NAMES[meal],
               "食物明细": descriptions, "营养来源": "训记官方食物库和包装营养表" if custom and selections else "包装营养表" if custom else "训记官方食物库",
               "合计营养": {k: round(v, 2) for k, v in totals.items()},
               "营养单位": "cal 为 kcal，protein、fat、carb 为 g"}
    if custom:
        payload["_labels"] = custom
        today = client.read("food", food_query(day, day), refresh=True)
        preview["当天已有餐食"] = [
            {"餐次": MEAL_NAMES.get(kind,kind), "食物": f.get("name"), "数量": f.get("amount"), "单位": f.get("unit")}
            for record in today.get("days", []) for kind, f in meal_items(record)
        ]
    return save_draft(client, "save_food", payload, preview)


def get_draft(client, draft):
    row = client.db.execute("SELECT * FROM drafts WHERE id=?", (draft,)).fetchone()
    if row is None or row["owner"] != client.owner(row["action"]):
        raise XunjiError("当前凭据没有对应的草稿。")
    return row


def finish(client, draft, read_action, result):
    with client.db:
        client.invalidate(read_action)
        client.db.execute("UPDATE drafts SET state='done', result=? WHERE id=?", (encode(result), draft))
    return result


def commit(client, draft):
    row = get_draft(client, draft)
    if row["state"] == "done":
        return json.loads(row["result"])
    if row["state"] != "ready":
        raise XunjiError(f"草稿状态 {row['state']}。请刷新并核对训记对应日期；此草稿不会自动重发。")
    action = row["action"]
    read_action = {"save_food": "food", "save_body": "body"}[action]
    payload = json.loads(row["payload"])
    for index, proposal in payload.pop("_labels", {}).items():
        uid = proposal["uniquekey"]
        reference = food_labels.binding(client.db, row["owner"], uid)
        if reference is None:
            created = client.post("custom_food", {"client_request_id": uid, "dry_run": False, "food": proposal}, retry_read=True)
            reference = created.get("food") if isinstance(created, dict) else None
            with client.db:
                food_labels.keep_binding(client.db, row["owner"], uid, reference)
        payload["foods"][int(index)].update({key: reference[key] for key in ("name","uniquekey","units","ntr")})
    if action == "save_body":
        entry = payload["records"][0]
        day = datetime.fromisoformat(entry["datestr"]).date()
        previous = current_body(client, day, entry["type"])
        if previous != entry["value"] and previous != json.loads(row["preview"])["原值"]:
            raise XunjiError("原记录自预览后已变化，请重新预览最新差异。")
        payload["confirmed"] = True
    payload["dry_run"] = False
    with client.db:
        changed = client.db.execute("UPDATE drafts SET state='sending' WHERE id=? AND state='ready'", (draft,)).rowcount
    if not changed:
        raise XunjiError("此草稿正在处理或已处理，请查看草稿状态。")
    if action == "save_body" and previous == entry["value"]:
        return finish(client, draft, read_action, {"状态": "训记原记录已是该数值"})
    try:
        result = client.post(action, payload)
    except XunjiRejected:
        with client.db:
            client.db.execute("UPDATE drafts SET state='ready' WHERE id=?", (draft,))
        raise
    except XunjiError as exc:
        with client.db:
            client.invalidate(read_action)
            client.db.execute("UPDATE drafts SET state='unknown' WHERE id=?", (draft,))
        raise XunjiError(f"{exc}。本次提交结果待核对，请刷新当日记录后决定下一步。") from None
    if action == "save_body" and entry["type"] == "weight":
        from nutrition_goals import observe_weight
        with client.db:
            observe_weight(client.db, "训记/" + client.owner("body"), str(day), entry["value"])
            result = finish(client, draft, read_action, result)
        return result
    return finish(client, draft, read_action, result)
