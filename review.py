"""将有日期和来源的训记快照整理为中文周报。"""

import calendar
import json
from datetime import datetime, timedelta
from math import isfinite
from statistics import mean
from health_sync import paired_week

from xunji import PRIVATE, SHANGHAI, XunjiError, day_now


def train_query(day, full=False):
    return {"schema_version": "train_open_api_v2", "datestr": day.isoformat(), "include_full_data": full}


def weight_query(start, end):
    return {"start_date": start.isoformat(), "end_date": end.isoformat(), "types": ["weight"],
            "include_records": True, "include_latest": True, "limit": 500, "offset": 0}


def food_query(start, end):
    today = day_now()
    def shift(months):
        year, month = divmod(today.year * 12 + today.month - 1 + months, 12)
        day = min(today.day, calendar.monthrange(year, month + 1)[1])
        return today.replace(year=year, month=month + 1, day=day)
    earliest, latest = shift(-12), shift(3)
    if not earliest <= start <= end <= latest:
        raise XunjiError(f"饮食查询可用区间为 {earliest} 至 {latest}，请在区间内选择起止日。")
    return {"start_date": start.isoformat(), "end_date": end.isoformat(), "include_detail": True}


def plan_list():
    return {"schema_version": "plan_open_api_v1", "action": "list"}


def plan_query(ref, start, end):
    if not 0 <= (end - start).days < 92:
        raise XunjiError("官方计划每次最多查询连续 92 天。")
    return {"schema_version": "plan_open_api_v1", "action": "get", "plan_ref": ref,
            "start_date": start.isoformat(), "end_date": end.isoformat(), "include_movements": True}


def number(value):
    try:
        n = float(value)
        return n if isfinite(n) else None
    except (ValueError, TypeError):
        return None


def required_list(obj, key):
    if not isinstance(obj, dict) or not isinstance(obj.get(key), list):
        raise XunjiError(f"训记响应缺少列表 {key}，无法统计这部分数据。")
    return obj[key]


def weight_section(response, start, end, profile):
    weights = {}
    for record in required_list(response, "records"):
        d = record.get("datestr", "")
        value = number(record.get("value"))
        if start.isoformat() <= d <= end.isoformat() and record.get("type") == "weight" and record.get("unit") == "kg" and value is not None:
            weights[d] = value
    lines = [f"## 体重（{start:%m-%d} 至 {end:%m-%d}）", ""]
    if not weights:
        lines.append("查询期内没有以 kg 记录的体重。")
        return lines
    latest = max(weights)
    current = weights[latest]
    lines.append(f"最近一次为 {latest} 的 **{current:g} kg**，窗口内共 {len(weights)} 个称重日。")
    if "target_kg" in profile:
        target = profile["target_kg"]
        gap = target - current
        if gap:
            label = "还差" if gap > 0 else "已高于目标"
            lines.append(f"目标 {target:g} kg，{label} {abs(gap):g} kg。")
        else:
            lines.append(f"本次称重达到目标 {target:g} kg。")
    lines.extend(["", " | ".join(f"{d[5:]}　{weights[d]:g} kg" for d in sorted(weights))])
    recent, previous = [], []
    for d, value in weights.items():
        age = (end - datetime.fromisoformat(d).date()).days
        if age < 7:
            recent.append(value)
        elif age < 14:
            previous.append(value)
    if len(recent) >= 3 and len(previous) >= 3:
        change = mean(recent) - mean(previous)
        lines.extend(["", f"本周 {len(recent)} 个称重日的均值 {mean(recent):.2f} kg，上周 {len(previous)} 个称重日的均值 {mean(previous):.2f} kg，差值 {change:+.2f} kg。"])
    else:
        lines.extend(["", f"近两个 7 天窗口分别有 {len(previous)}、{len(recent)} 个称重日。积累更多晨重后再比较周均值。"])
    return lines


def describe_sets(movement):
    sets = movement.get("sets") or []
    done = [s for s in sets if s.get("done") is True]
    if not done:
        return f"{movement.get('name', '动作')}（记录型动作或没有已完成组）"
    runs = []
    for s in done:
        if s.get("items"):
            label = "、".join(i.get("name", "子动作") for i in s["items"])
        elif s.get("reps") not in (None, ""):
            weight, unit = s.get("weight"), s.get("unit") or ""
            load = f"{weight} {unit} × " if weight not in (None, "") and not s.get("selfWeight") else ""
            label = f"{load}{s['reps']} 次"
        else:
            label = "已完成"
        if s.get("setType") == "热":
            label += "（热身）"
        if runs and runs[-1][0] == label:
            runs[-1][1] += 1
        else:
            runs.append([label, 1])
    details = "、".join(f"{label} × {n} 组" if n > 1 else label for label, n in runs)
    return f"{movement.get('name', '动作')}　{details}"


def training_section(results):
    sessions = [(d, t) for d, r in results for t in required_list(r, "trains")]
    lines = ["## 训练", "", f"训记返回 {len(sessions)} 次训练，分布在 {len({d for d, _ in sessions})} 天。"]
    truncated = any(r.get("truncated") for _, r in results)
    for d, train in sessions:
        moves = train.get("movements") or []
        truncated |= bool(train.get("truncated") or any(m.get("truncated") for m in moves))
        title = train.get("title") or "训练"
        start, end = number(train.get("start")), number(train.get("end"))
        duration = f"，约 {(end - start) / 60000:.0f} 分钟" if start and end and end > start else ""
        lines.extend(["", f"### {d:%m-%d} {title}{duration}", ""])
        lines.extend(f"- {describe_sets(m)}" for m in moves)
    if truncated:
        lines.extend(["", "训记标记了截断，以上只统计返回的部分。"])
    return lines


def meal_items(day):
    foods = day.get("foods")
    records = foods.get("records") if isinstance(foods, dict) else foods
    if isinstance(records, list) and records:
        return [(f.get("meal_type") or f.get("mealType") or "餐次未标注", f)
                for f in records if isinstance(f, dict)]
    meals = day.get("meals")
    if isinstance(meals, list):
        groups = [(m.get("meal_type") or m.get("name") or "餐次未标注", m) for m in meals if isinstance(m, dict)]
    elif isinstance(meals, dict):
        groups = meals.items()
    else:
        return []
    entries = []
    for name, group in groups:
        foods = group.get("foods", group.get("items")) if isinstance(group, dict) else group
        if isinstance(foods, list):
            entries.extend((name, f) for f in foods if isinstance(f, dict))
    return entries


def water_amount(day):
    foods = day.get("foods")
    water = foods.get("water") if isinstance(foods, dict) else None
    if isinstance(water, dict) and isinstance(water.get("values"), list):
        values = [number(entry.get("value")) for entry in water["values"] if isinstance(entry, dict)]
        amounts = [v for v in values if v is not None and v > 0]
        if amounts:
            return sum(amounts), len(amounts)
    totals = day.get("totals")
    value = number(totals.get("totalWater")) if isinstance(totals, dict) else None
    return (value, None) if value is not None and value > 0 else (None, None)


def food_section(response):
    days = required_list(response, "days")
    lines = ["## 饮食", ""]
    if not days:
        return lines + ["查询范围内没有饮食记录。摄入量未知，无法计算日均热量或蛋白质。"]
    lines.append(f"训记返回 {len(days)} 条日明细。以下合计只覆盖已登记且可以换算的食物。")
    labels = {"breakfast": "早餐", "morning": "早餐", "lunch": "午餐", "noon": "午餐",
              "dinner": "晚餐", "night": "晚餐", "snack": "中午加餐", "morning-added": "早上加餐",
              "noon-added": "中午加餐", "night-added": "晚上加餐", "preworkout": "练前餐", "postworkout": "练后餐"}
    for day in days:
        day_label = day.get("datestr") or day.get("date") or "日期未标注"
        lines += ["", f"### {day_label}", ""]
        water, count = water_amount(day)
        if water is not None:
            times = f"，共 {count} 笔" if count else ""
            lines.append(f"训记饮水 {water:g} mL{times}。")
        items = meal_items(day)
        if not items:
            lines.append("当天没有可辨识的食物份量，热量和蛋白质摄入未知。")
            continue
        totals = dict.fromkeys(("cal", "protein", "fat", "carb"), 0.0)
        accounted = 0
        for meal, food in items:
            amount, unit = food.get("amount"), food.get("unit") or ""
            portion = f"{amount} {unit}" if amount is not None else "份量未标注"
            lines.append(f"- {labels.get(meal, meal)} · {food.get('name') or '名称未标注'}　{portion}")
            # 未知单位、缺失营养和菜品照片都不足以换算实际摄入。
            grams = number(amount) if unit in ("g", "克") else None
            ntr = food.get("ntr")
            if grams is None or grams <= 0 or not isinstance(ntr, dict):
                continue
            values = {k: number(ntr.get(k)) for k in totals}
            if any(v is None or v < 0 for v in values.values()):
                continue
            for key in totals:
                totals[key] += grams * values[key] / 100
            accounted += 1
        if accounted:
            lines += ["", f"按份量可核算 {accounted}/{len(items)} 项，共 {totals['cal']:.0f} kcal，"
                      f"蛋白质 {totals['protein']:.1f} g、脂肪 {totals['fat']:.1f} g、碳水 {totals['carb']:.1f} g。"]
        else:
            lines.extend(["", "食物份量或每 100 g 营养不全，摄入合计待核对。"])
    return lines


def weekly(client, end, refresh=False):
    if end > day_now():
        raise XunjiError("请选择今天或过去的日期作为周报截止日。")
    start, weight_start = end - timedelta(days=6), end - timedelta(days=27)
    profile_path = PRIVATE / "profile.json"
    profile = json.loads(profile_path.read_text(encoding="utf-8")) if profile_path.exists() else {}
    weight = client.read("body", weight_query(weight_start, end), refresh=refresh)
    food = client.read("food", food_query(start, end), refresh=refresh or end == day_now())
    days = [start + timedelta(days=n) for n in range(7)]
    training = [(d, client.read("training", train_query(d), refresh=refresh)) for d in days]
    lines = [f"# {start.isoformat()} 至 {end.isoformat()} 训记周报", "",
             f"数据来源为训记。生成时间 {datetime.now(SHANGHAI):%Y-%m-%d %H:%M}。"]
    if end == day_now():
        lines.append("截止日仍在进行中。")
    if "height_cm" in profile:
        lines.append(f"自报脱鞋身高约 {profile['height_cm']:g} cm。")
    lines += ["", *weight_section(weight, weight_start, end, profile), "",
              *training_section(training), "", *food_section(food)]
    days_with_food = {item.get("datestr") or item.get("date"): item.get("totals") or {}
                      for item in required_list(food, "days") if meal_items(item)}
    lines += paired_week(client.db, start, end, training, days_with_food)
    return "\n".join(lines) + "\n"
