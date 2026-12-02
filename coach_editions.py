"""为 Codex 编写的评语补上可复算的数据、动作卡、图表和日历。"""

from datetime import date, datetime, timedelta
from hashlib import sha256
from statistics import mean

from coach_reports import REPORT_DIR, ReportConflict, content, publish, read_report
from exercise_guides import guided_plan
from health_sync import parse_time
from review import describe_sets, number
from training_cycle import (
    REST,
    SPLITS,
    calendar,
    carried_preview,
    feedback,
    feedback_hash,
    last_performance,
    next_split_plan,
    prescription,
    save_split_preview,
    session_plan,
    validate,
    working,
)
from nutrition_goals import evening_foods, evening_suggestions, morning_history
from training_history import sessions
from xunji import SHANGHAI, encode


def series(first, last):
    return [first + timedelta(days=i) for i in range((last - first).days + 1)]


def health_value(data, d, key):
    return data["health"].get(str(d), {}).get("metrics", {}).get(key, {}).get("value")


def make_chart(title, unit, days, values, note):
    return dict(
        title=title, unit=unit, points=[[d.strftime("%m/%d"), values.get(str(d))] for d in days], note=note
    )


def section(title, *paragraphs, items=()):
    return {"title": title, "paragraphs": [p for p in paragraphs if p], "items": list(items)}


def session_items(trains):
    items = []
    for t in trains:
        title = t.get("title") or "训练"
        elapsed = (t.get("end") or 0) - (t.get("start") or 0)
        duration = f" · {elapsed / 60000:.0f} 分钟" if elapsed > 0 else ""
        moves = [m for m in t.get("movements", []) if working(m)]
        details = [describe_sets({**m, "sets": working(m)}) for m in moves]
        count = sum(len(working(m)) for m in moves)
        items.append(
            f"{title}{duration}"
            + (f"，已勾选 {count} 个正式组。" if count else "，这条记录没有已勾选的力量工作组。")
        )
        items.extend(details)
    return items


def health_session_items(data, day):
    workouts = data["health"].get(str(day), {}).get("workouts", [])
    match = data.get("health_workout_matches", {}).get(str(day), {})
    linked = set(match.get("matched", []))
    items = []
    for w in sorted(workouts, key=lambda w: w["start"]):
        start = parse_time(w["start"]).astimezone(SHANGHAI)
        end = parse_time(w["end"]).astimezone(SHANGHAI)
        source = w["source"].partition(" · ")[0]
        line = f"{source} · {w['type']} {start:%H:%M}–{end:%H:%M}，运动 {w['minutes']:.0f} 分钟"
        if w.get("avgHR") is not None:
            line += f"，平均心率 {w['avgHR']:.0f} 次/分"
        if w.get("maxHR") is not None:
            line += f"，最高 {w['maxHR']:.0f} 次/分"
        line += "。与训记对应时段合并计课。" if w["id"] in linked else "。该摘要目前仅见于 Apple 健康。"
        items.append(line)
    return items


def add_weekly_plans(client, program, day, slots, overrides):
    cycle = (*SPLITS, REST)
    next_split = None
    for slot in slots:
        if slot["split"] not in cycle:
            continue
        target = date.fromisoformat(slot["day"])
        expected = next_split or slot["split"]
        plan = overrides.get(slot["day"])
        if plan is None and target == day:
            plan = prescription(client, program, day)
        if plan is None and expected in SPLITS:
            carried = carried_preview(client, program, target, expected)
            if carried and date.fromisoformat(carried["carried_from"]) <= day:
                plan = carried
            else:
                plan = session_plan(client, program, target, expected, min(day, target - timedelta(days=1)))
        split = expected
        if plan:
            validate(plan, target)
            split = plan["split"]
            if plan["moves"]:
                slot["plan"] = guided_plan(plan)
        slot["split"] = split
        # 临时休息后仍排原课型。正常轮到休息时，下次从推日接起。
        next_split = expected if split == REST and expected != REST else cycle[(cycle.index(split) + 1) % len(cycle)]


def build(client, kind, day, data, editorial=None):
    editorial = editorial or {}
    profile = data["profile"]
    program = profile.get("coaching", {}).get("program")
    prefs = profile.get("coaching", {})
    tomorrow = day + timedelta(days=1)
    end = day - timedelta(days=1) if kind == "weekly" else day
    first = end - timedelta(days=6)
    days = series(first, end)
    previous = series(first - timedelta(days=7), first - timedelta(days=1))
    rows = sessions(client, previous[0], day)
    actual = rows.get(str(day), [])
    replies = feedback(client, day)
    ready = bool(replies and not replies[-1].get("pending"))
    target = tomorrow if kind == "nightly" else day
    plan = None
    if kind == "daily" or kind == "nightly" and ready:
        plan = editorial.get("plan") or (prescription(client, program, target) if program else None)
        if plan:
            validate(plan, target)
    same_plan = (
        next_split_plan(client, program, day, plan, editorial.get("next_split"))
        if kind == "nightly" and program and ready
        else None
    )
    if plan and same_plan and same_plan["day"] == plan["day"]:
        plan = same_plan
    if prefs.get("exercise_card_guidance"):
        if plan:
            plan = guided_plan(plan)
        if same_plan:
            same_plan = guided_plan(same_plan)
    archive = data["archive"]
    recorded = {
        r["datestr"]: float(r["value"])
        for r in (data["weights"] or [])
        if r.get("type") == "weight" and r.get("unit", "kg") == "kg" and number(r.get("value")) is not None
    }
    for d in sorted(data["health"]):
        v = health_value(data, d, "weight")
        if v is not None:
            recorded.setdefault(d, v)
    recorded = {d: v for d, v in recorded.items() if d <= str(end)}
    weight_days = series(end - timedelta(days=27), end)
    last_weight = sorted(recorded)[-1] if recorded else None
    sleeps = {
        str(d): round(v / 60, 2) for d in previous + days if (v := health_value(data, d, "sleep")) is not None
    }
    weekly_sleep = [sleeps[str(d)] for d in days if str(d) in sleeps]
    diet = data["food"]

    def logged(d):
        return bool(diet.get(str(d), {}).get("items"))

    def total(d, key):
        return (diet.get(str(d), {}).get("totals") or {}).get(key)

    energy = {str(d): total(d, "totalCal") for d in days if logged(d)}
    protein = {str(d): total(d, "totalProtein") for d in days if logged(d)}
    complete = [d for d in days if logged(d) and data["meal_coverage"].get(str(d)) == "complete"]
    observed = [
        (d, t) for d in days for t in rows.get(str(d), []) if any(working(m) for m in t.get("movements", []))
    ]
    mins = prefs.get("sleep_hours_min", 7)
    window = f"{days[0]:%m/%d}–{end:%m/%d}"
    target_weight = profile.get("target_kg")
    headings = {"daily": "今天的训练与恢复", "nightly": "今天练得怎么样", "weekly": "这一周的训练与增重"}
    doc = {
        "headline": editorial.get("headline") or headings[kind],
        "lead": editorial.get("lead")
        or (
            f"回看 {window} 的实练、饮食和睡眠，确定下一周的安排。"
            if kind == "weekly"
            else (
                "回顾今天的工作组，留一句反馈给明天。"
                if kind == "nightly"
                else "结合最近实练和恢复状态，安排今天的一餐、一课和睡眠。"
            )
        ),
        "metrics": [],
        "sections": [],
        "charts": [],
        "editorial": editorial,
    }
    dated_feedback = replies if kind == "nightly" else feedback(client, day - timedelta(days=1))
    if kind != "weekly" and dated_feedback:
        doc["feedback_version"] = sha256(encode(dated_feedback).encode()).hexdigest()
    if plan:
        doc["plan"] = plan
    if same_plan:
        doc["next_split"] = same_plan
    metrics, sections = doc["metrics"], doc["sections"]
    if plan:
        label = "明日预览" if kind == "nightly" else "今日安排"
        metrics.append([label, "休息" if not plan["moves"] else plan["split"] + "日"])
        if plan["moves"] and plan.get("duration"):
            metrics.append(["预留时间", plan["duration"].partition("，")[0]])
    if last_weight:
        metrics.append(["最近体重 · " + last_weight[5:], f"{recorded[last_weight]:g} kg"])
    if target_weight:
        metrics.append(["目标体重", f"{target_weight:g} kg"])
    if kind == "weekly":
        metrics.append(["实际力量课", f"{len(observed)} 堂"])
    elif actual:
        metrics.append(["当日训记", f"{len(actual)} 堂"])
    if weekly_sleep:
        metrics.append(["近七天平均睡眠", f"{mean(weekly_sleep):.1f} 小时"])
    sections.extend(editorial.get("sections", []))

    if kind == "weekly":
        summaries = [
            f"{d:%m/%d} · "
            + (t.get("title") or "训练")
            + "　"
            + str(sum(len(working(m)) for m in t.get("movements", [])))
            + " 个正式组"
            for d, t in observed
        ]
        sections.append(
            section(
                "本周实际完成", f"{window} 共记录 {len(observed)} 堂有已完成力量组的训练。", items=summaries
            )
        )
        changes = []
        for split in (program or {}).get("templates", {}).values():
            name = split[0]["name"]
            current, move = last_performance(
                {k: v for k, v in rows.items() if str(first) <= k <= str(end)}, name
            )
            prior, old = last_performance({k: v for k, v in rows.items() if k < str(first)}, name)
            if move:
                changes.append(
                    current
                    + "　"
                    + describe_sets({**move, "sets": working(move)})
                    + (
                        "。对照 " + prior + "　" + describe_sets({**old, "sets": working(old)})
                        if old
                        else "。前一周缺少同动作实绩。"
                    )
                )
        if changes:
            sections.append(section("主动作对比", items=changes))
        averages = []
        for label, period in (("前一周", previous), ("本周", days)):
            vals = [recorded[str(d)] for d in period if str(d) in recorded]
            averages.append(f"{label} {len(vals)} 个称重日" + (f"，均值 {mean(vals):.2f} kg" if vals else ""))
        sections.append(
            section("体重与记录频率", "。".join(averages) + "。按相同晨间条件称重，每周争取记录四次。")
        )
    else:
        details = session_items(actual)
        health_details = health_session_items(data, day)
        if not details:
            details = ["截至出报时，训记没有当天训练记录。"] if str(day) in rows else ["当天训记数据待读取。"]
        sections.append(section("今日训练实绩", items=details))
        if health_details:
            sections.append(section("手表记录的运动时段", items=health_details))
        if kind == "nightly":
            if replies:
                sections.append(section("你的训练反馈", items=[r["note"] for r in replies]))
            if not ready:
                first_move = next((m for t in actual for m in t.get("movements", []) if working(m)), None)
                ask = (
                    (
                        f"{first_move['name']}最后一组大约还能做几次？"
                        if first_move and not working(first_move)[-1].get("rpe")
                        else "今天哪一项最需要下次调整？"
                    )
                    if actual
                    else (
                        "手表有今天的运动时段。你还做了哪些力量组？"
                        if health_details
                        else "今天是休息、还在训练，还是有一堂课尚未同步？"
                    )
                )
                question = editorial.get("question") or (ask + " 明天有想避开的动作或时间变化吗？")
                doc["question"] = question
                sections.append(
                    section("给教练留句话", question, "收到反馈后更新明天的安排和下一个同课型的训练预览。")
                )
            else:
                sections.append(
                    section("明日预览", "可继续在教练对话调整动作和重量。次日早报发布后开放训记模版确认。")
                )
        elif program and plan:
            prior = feedback(client, day - timedelta(days=1))
            sections.append(
                section(
                    "今天处方的依据",
                    ("昨晚反馈　" + prior[-1]["note"])
                    if prior and not prior[-1].get("pending")
                    else "截至早报尚未收到完整的昨晚反馈，本次按最近完成组和可用的恢复数据安排。",
                )
            )

    logged_days = [d for d in days if logged(d)]
    comparisons = data.get("nutrition", {})
    if kind != "weekly" and str(day) in comparisons:
        doc["nutrition"] = comparisons[str(day)]
    target_note = (" " + morning_history(day, comparisons)) if kind == "daily" else ""
    if kind == "daily" and last_weight and target_weight:
        dated_weights = [
            (d, recorded[d]) for d in sorted(recorded) if str(day - timedelta(days=7)) <= d < str(day)
        ]
        target_note += f"最近一次体重为 {last_weight[5:]} 的 {recorded[last_weight]:g} kg，目标体重 {target_weight:g} kg。"
        if len(dated_weights) >= 2:
            target_note += (
                f"过去七天有 {len(dated_weights)} 个称重日，均值 {mean(v for d, v in dated_weights):.1f} kg。"
            )
        else:
            target_note += "近七天可比较的称重日不足两天，先积累同条件晨重，再用周趋势复核热量。"
    if kind == "weekly":
        prior_complete = [
            d for d in previous if logged(d) and data["meal_coverage"].get(str(d)) == "complete"
        ]
        food_note = f"七天里 {len(logged_days)} 天有餐食记录，{len(complete)} 天由本人确认记全。前一周确认记全 {len(prior_complete)} 天。"
        if complete:
            cal = [total(d, "totalCal") for d in complete if total(d, "totalCal") is not None]
            if cal:
                food_note += f"完整记录日平均 {mean(cal):.0f} kcal。"
    elif kind == "nightly":
        food_note = evening_foods(diet.get(str(day), {}).get("items", []))
    elif logged(day):
        v, p = total(day, "totalCal"), total(day, "totalProtein")
        food_note = f"今天已登记 {len(diet[str(day)]['items'])} 项食物。"
        if v is not None and p is not None:
            food_note += f"合计 {v:.0f} kcal、蛋白质 {p:.1f} g。"
        if day in complete:
            food_note += "你已确认全天记全。"
    else:
        food_note = "今天的餐食明细尚待补充。"
    large = [
        item
        for item in diet.get(str(day), {}).get("items", [])
        if item.get("unit") == "g" and isinstance(item.get("amount"), (float, int)) and item["amount"] >= 1500
    ]
    next_meal = "先核对晚餐、加餐与饮水记录，再安排下一餐。"
    if kind == "daily" and doc.get("nutrition"):
        goals = {r["key"]: r["goal"]["value"] for r in doc["nutrition"]["rows"] if r["goal"]}
        if "energy" in goals:
            next_meal = f"今天按训记约 {goals['energy']:,.0f} kcal 安排。早餐可用 40 g 干燕麦、250 mL 牛奶和一根香蕉；午、晚餐各留一份主食，按实际份量登记，晚餐前再看剩余额度。"
            if "carb" in goals and "protein" in goals:
                next_meal += f"如果分三餐和一次加餐，先为每顿正餐预留约 {goals['carb'] * 0.27:.0f} g 碳水和 {goals['protein'] * 0.27:.0f} g 蛋白质，余量留给加餐，按食欲和训练时间调配。"
    if kind != "weekly" and large:
        detail = "、".join(f"{i['name']} {i['amount']:,.0f} g" for i in large)
        next_meal = (
            f"请先核实本人实际摄入份量，当前有单项登记为{detail}。今晚照常安排正餐，待核实后再决定加餐。"
        )
    if kind == "nightly":
        day_items = diet.get(str(day), {}).get("items", [])
        nutrition = doc.get("nutrition") or {"items": len(day_items)}
        action = (editorial.get("nutrition_action") or "").strip()
        advice = (
            [line.strip() for line in action.splitlines() if line.strip()]
            if action
            else evening_suggestions(nutrition, day_items)
        )
        if large:
            advice = [next_meal] + (
                advice
                if action
                else [
                    "若晚餐还没吃，可以按平常饭量选米饭、鱼或豆腐和青菜。已经吃饱就休息，明天早餐按原计划吃一碗燕麦配牛奶或豆浆。"
                ]
            )
        if doc.get("nutrition"):
            doc["nutrition"] = dict(nutrition, food_note=food_note, advice=advice)
            sections.append(section("近七天饮食趋势"))
        else:
            sections.append(section("饮食与加餐", food_note, *advice))
    else:
        sections.append(
            section("饮食与加餐", food_note + target_note, editorial.get("nutrition_action") or next_meal)
        )
    if weekly_sleep:
        text = f"{window} 有 {len(weekly_sleep)} 天睡眠数据，平均 {mean(weekly_sleep):.1f} 小时，其中 {sum(n < mins for n in weekly_sleep)} 天低于 {mins} 小时。"
    else:
        text = "本期尚缺已配对手机的睡眠数据。"
    if kind == "weekly":
        before = [sleeps[str(d)] for d in previous if str(d) in sleeps]
        if before:
            text += f"前一周有 {len(before)} 天可比较，记录日平均 {mean(before):.1f} 小时。"
    sleep_action = (
        editorial.get("sleep_action")
        or f"今晚从明早的起床时间倒推约 {prefs.get('sleep_opportunity_hours', 8)} 小时，留出就寝时间。"
    )
    sections.append(section("睡眠与恢复", text + "按北京自然日汇总。", sleep_action))
    doc["charts"] = [
        make_chart("近四周体重", "kg", weight_days, recorded, "同日只计一个观测"),
        make_chart("睡眠时长", "小时", days, sleeps, "北京自然日"),
        make_chart("已登记热量", "kcal", days, energy, "只展示已登记食物"),
        make_chart("已登记蛋白质", "g", days, protein, "空白日期待补记录"),
    ]
    food_anchor = "近七天饮食趋势" if kind == "nightly" and doc.get("nutrition") else "饮食与加餐"
    for chart_info, anchor in zip(doc["charts"], ("体重与记录频率", "睡眠与恢复", food_anchor, food_anchor)):
        chart_info["section"] = anchor
    longitudinal = sessions(client, "0001-01-01", end)
    for template in (program or {}).get("templates", {}).values():
        name = template[0]["name"]
        weights = {}
        for d, trains in reversed(longitudinal.items()):
            _, m = last_performance({d: trains}, name)
            if m:
                sets = [
                    v
                    for s in working(m)
                    if s.get("unit") == "kg" and (v := number(s.get("weight"))) is not None
                ]
                if sets:
                    weights[d] = max(sets)
            if len(weights) >= 6:
                break
        if weights:
            training_days = [date.fromisoformat(k) for k in reversed(weights)]
            spec = make_chart(
                name + " · 最近工作重量",
                "kg",
                training_days,
                weights,
                "每个点为一次训练的最高完成重量，按训练次序排列",
            )
            spec["section"] = "本周实际完成" if kind == "weekly" else "今日训练实绩"
            doc["charts"].append(spec)
    if program and kind == "weekly":
        start = date.fromisoformat(program["start"])
        course = calendar(client, program, max(day, start), 7)
        if day < start:
            course = [
                {
                    "day": str(d),
                    "split": (
                        "已练 " + (rows.get(str(d)) or [{}])[0].get("title", "")
                        if rows.get(str(d))
                        else "原课表"
                    ),
                }
                for d in series(day, min(day + timedelta(days=6), start - timedelta(days=1)))
            ] + course
        doc["calendar"] = course[:7]
        if prefs.get("exercise_card_guidance"):
            add_weekly_plans(client, program, day, doc["calendar"], editorial.get("weekly_plans") or {})
    if not plan:
        from report_view import MEDIA

        doc["techniques"] = list(
            dict.fromkeys(
                m["name"]
                for _, t in observed
                for m in t.get("movements", [])
                if m.get("name") in MEDIA and working(m)
            )
        )[:2]
    matches = data.get("health_workout_matches", {})
    matched = sum(matches.get(str(d), {}).get("matched_sessions", 0) for d in days)
    fragments = sum(len(matches.get(str(d), {}).get("matched", [])) for d in days)
    extra = sum(len(matches.get(str(d), {}).get("additional", [])) for d in days)
    errors = [k for k, v in data["sources"].items() if v.get("error")]
    hidden_dates = set(prefs.get("hidden_report_gap_dates", ()))
    report_gaps = [gap for gap in archive["gaps"] if gap["day"] not in hidden_dates]
    sections.append(
        section(
            "资料覆盖",
            f"训记历史核实 {archive['checked_days']} 天、{archive['sessions']} 堂。最早训练 {archive['first_session'] or '待核实'}。"
            + f"本期 Apple 健康的 {fragments} 条运动摘要与 {matched} 堂训记训练时段匹配，另有 {extra} 条待核对的运动摘要。",
            ("历史待补明细　" + "、".join(g["day"] + " " + g["error"] for g in report_gaps[:8]))
            if report_gaps
            else "",
            ("部分读取使用快照或待补录　" + "、".join(errors)) if errors else "",
        )
    )
    return doc


def publish_edition(client, kind, day, data, editorial, base, folder=REPORT_DIR):
    baseline = None
    if kind == "daily":
        last_night = content(read_report("nightly", day - timedelta(days=1), folder)) or {}
        baseline = last_night.get("plan")
    doc = build(client, kind, day, data, editorial)
    if kind == "daily" and doc.get("plan"):
        plan = doc["plan"]
        forecast = data.get("cycle_today") or {}
        source = plan.get("carried_from") or (
            forecast.get("carried_from") if forecast.get("split") == plan["split"] else None
        )
        if source and not baseline:
            baseline = (content(read_report("nightly", date.fromisoformat(source), folder)) or {}).get(
                "next_split"
            )
        if baseline or source:

            def loads(p):
                return [
                    (m["name"], m["weight"], m["unit"], m["sets"], m["reps"], m["rest"], m.get("warmup", []))
                    for m in p["moves"]
                ]

            same = baseline and plan["split"] == baseline["split"] and loads(plan) == loads(baseline)
            note = "复核后沿用预览中的动作、重量、组次和休息。" if same else "今天的执行安排有调整。"
            if baseline and not same:
                older = {m[0]: m[1:] for m in loads(baseline)}
                changes = [m[0] for m in loads(plan) if older.pop(m[0], None) != m[1:]]
                note += "变动涉及" + "、".join(changes + list(older) or [plan["split"] + "日"]) + "。"
            review = (
                editorial.get("plan_review") or plan.get("reason") or "已核对最近完成组和当前可用的恢复记录。"
            )
            doc["sections"].insert(
                0,
                section(
                    "晚间预览复核", ("沿用 " + source + " 的同课型反馈。" if source else "") + note, review
                ),
            )
    result = publish(client.db, kind, day, doc, data["cutoff"], base, folder)
    if kind == "nightly":
        save_split_preview(
            client,
            day,
            doc.get("next_split"),
            doc.get("feedback_version") or feedback_hash([]),
            result["version"],
            folder,
        )
    return result


def revise_feedback(client, day, data, today, load_briefing, folder=REPORT_DIR):
    """反馈归到训练日。重读并合并并发发布的评语，保留已经发布的早报。"""
    results = []
    cutoff = datetime.fromisoformat(data["cutoff"]).astimezone(SHANGHAI)
    targets = [(day, "nightly"), (day + timedelta(days=1), "daily")]
    from coach_reports import published

    program = data["profile"].get("coaching", {}).get("program")
    if program:
        from training_cycle import actual_split

        split = actual_split(client, program, day)
        for d, k in sorted(published(folder)):
            if k == "daily" and day + timedelta(days=1) < d <= today and split:
                prior_plan = (content(read_report(k, d, folder)) or {}).get("plan") or {}
                if prior_plan.get("carried_from") == str(day) or (
                    prior_plan.get("split") == split
                    and not any(
                        actual_split(client, program, day + timedelta(days=i)) == split
                        for i in range(1, (d - day).days)
                    )
                ):
                    targets.append((d, k))
    for target, kind in targets:
        source = None
        for attempt in range(3):
            current = read_report(kind, target, folder)
            if kind == "daily" and (target > today or current is None):
                break
            if kind == "nightly" and current is None and day == today and cutoff.hour < 21:
                break
            replies = feedback(client, day)
            version = sha256(encode(replies).encode()).hexdigest()
            earlier = content(current) or {}
            if (
                current
                and earlier.get("feedback_version") == version
                and (
                    kind != "nightly"
                    or not program
                    or not actual_split(client, program, day)
                    or earlier.get("next_split")
                )
            ):
                results.append(current)
                break
            edit = dict(earlier.get("editorial") or {})
            if replies:
                last = replies[-1]
                if last.get("override") or last.get("completed"):
                    edit.pop("plan", None)
                if last.get("next_split") or last.get("completed"):
                    edit.pop("next_split", None)
            if source is None:
                source = data if target == day else load_briefing(target)
            try:
                updated = publish_edition(
                    client, kind, target, source, edit, current["version"] if current else "new", folder
                )
            except ReportConflict:
                if attempt == 2:
                    raise
            else:
                results.append(updated)
                break
    return results
