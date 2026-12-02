"""生成独立的中文 HTML。图表和动作图解内嵌，正文与用户反馈按文本转义。"""

from html import escape
import json
import math
from urllib.parse import urlsplit

from exercise_guides import guide_for

TITLES = {"daily": "日报", "nightly": "睡前报告", "weekly": "周报"}

CSS = """
:root{
  color-scheme:light dark;
  --paper:#f5f5f5;--surface:#ffffff;--ink:#111111;--dim:#525252;
  --line:#d4d4d4;--shade:#e7e7e7;--axis:#909090;--cover:#111111;
  background:var(--paper);color:var(--ink);
}
@media screen and (prefers-color-scheme:dark){
  :root{
    --paper:#121212;--surface:#202020;--ink:#f5f5f5;--dim:#bdbdbd;
    --line:#484848;--shade:#343434;--axis:#777777;--cover:#080808;
  }
}
*{box-sizing:border-box}body{margin:0;background:var(--paper);color:var(--ink);font:17px/1.65 "PingFang SC","Microsoft YaHei","Noto Sans CJK SC",sans-serif}
main{max-width:920px;margin:auto;padding:24px 22px 68px}header{background:var(--cover);color:#fff;padding:clamp(24px,5vw,54px);border-radius:3px;border-top:7px solid var(--line)}
header p{margin:14px 0 0;max-width:40em;color:#e4e4e4}.dateline{color:#d4d4d4;font-size:15px;font-weight:750;letter-spacing:.06em}
h1{font-size:clamp(32px,6vw,57px);line-height:1.12;letter-spacing:-.035em;margin:.35em 0}h2{font-size:clamp(23px,4vw,32px);line-height:1.24;margin:0 0 17px;letter-spacing:-.025em}
h3{font-size:20px;line-height:1.3;margin:0 0 8px}p{margin:8px 0}.section{padding:30px 0 8px;border-bottom:1px solid var(--line);padding-bottom:24px}
.grid,.metrics{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,250px),1fr));gap:12px}
.card,figure{margin:0;background:var(--surface);border:1px solid var(--line);padding:17px;border-radius:4px;break-inside:avoid}
.metrics{margin-top:14px;grid-template-columns:repeat(auto-fit,minmax(min(100%,135px),1fr))}.metrics .card{padding:13px}.value,.load{font-size:26px;font-weight:780;line-height:1.28;font-variant-numeric:tabular-nums}.muted,figcaption,small{color:var(--dim);font-size:14px}.load{margin:8px 0}.tag{display:inline-block;background:var(--shade);color:var(--ink);font-size:13px;font-weight:700;padding:1px 7px}strong{font-weight:720}
figure svg{display:block;width:100%;height:auto}.session{margin:12px 0}.session p+ul{margin-top:4px}ul{padding-left:1.3em;margin:8px 0}li{margin:4px 0}a{color:var(--ink);text-underline-offset:3px;font-weight:700}header a{color:inherit}
.move{border-top:3px solid var(--ink)}.history{border-left:3px solid var(--line);padding-left:9px}.calendar{display:grid;grid-template-columns:repeat(auto-fit,minmax(87px,1fr));gap:6px}.slot{border:1px solid var(--line);background:var(--surface);padding:8px}.slot b{display:block}.slot.rest{background:var(--shade)}
footer{margin-top:20px}details{margin:12px 0}summary{cursor:pointer;font-weight:700}figure svg text{fill:currentColor}.chart{font:11px sans-serif;color:var(--dim)}
.meal-heading{margin-top:22px}
.nutrition{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,150px),1fr));gap:8px}.nutrition article{padding:14px;background:var(--surface);border:1px solid var(--line)}.nutrition h3{font-size:16px}.nutrition .amount{font-weight:750;font-variant-numeric:tabular-nums;font-size:21px}.track{height:5px;margin:10px 0;background:var(--shade)}.track span{display:block;height:100%;background:var(--ink)}.nutrition small{display:block}.nutrition .state{font-size:14px;font-weight:650}.preview-label{margin-bottom:6px;font-size:14px;font-weight:700;color:var(--dim)}
@media(max-width:520px){main{padding:12px 12px 40px}.section{padding:23px 0 18px}.grid{grid-template-columns:1fr}header{padding:22px 18px}.calendar{grid-template-columns:repeat(4,1fr)}}
@media print{:root{color-scheme:light;--paper:#ffffff}main{max-width:100%;padding:0}header{print-color-adjust:exact}}
"""
MEDIA = {
    "杠铃卧推": (
        "胸前落点",
        "推回肩上方",
        "稳住肩胛和脚掌，侧视两端位置，沿可控轨迹往返。",
        "https://www.puregym.com/exercises/chest/bench-press/barbell-bench-press/",
    ),
    "宽距高位下拉": (
        "上方起点",
        "肘向下拉",
        "固定躯干，让双肘向下移动，控制拉杆回到起点。",
        "https://www.puregym.com/exercises/back/lat-exercises/lat-pulldown/",
    ),
    "哑铃保加利亚蹲": (
        "站稳起始",
        "屈膝下蹲",
        "后脚搭稳，前脚全脚掌支撑，向下屈膝再站起。",
        "https://www.puregym.com/exercises/legs/quad-exercises/squats/bulgarian-split-squat/",
    ),
}


def e(value):
    return escape(str(value), quote=True)


def technique(name):
    if name not in MEDIA:
        return ""
    a, b, tip, url = MEDIA[name]
    geometry = {
        "杠铃卧推": (
            '<path d="M10 58h92m-82 0v10m72-10v10M23 48h40l13 13 13 0M40 48l14-5 9-16"/><circle cx="16" cy="46" r="6"/><circle cx="63" cy="27" r="4"/>',
            '<path d="M10 58h92m-82 0v10m72-10v10M23 48h40l13 13 13 0M40 48l1-31"/><circle cx="16" cy="46" r="6"/><circle cx="41" cy="17" r="4"/>',
        ),
        "宽距高位下拉": (
            '<path d="M26 12h53m-26 0V4M53 38v20h20v10M52 41 38 29 30 13m24 28 12-13 9-15M38 61h22"/><circle cx="53" cy="31" r="6"/>',
            '<path d="M26 42h53m-26 0V4M53 38v20h20v10M52 43 38 54 30 43m24 0 14 11 7-11M38 61h22"/><circle cx="53" cy="31" r="6"/>',
        ),
        "哑铃保加利亚蹲": (
            '<path d="M38 23l3 20-10 20h-9m20-20 17 9 15-7h10m-13 3h20v17M42 27l4 16"/><circle cx="36" cy="16" r="6"/>',
            '<path d="M40 32l9 16-18 6-1 10h-9m28-16 11 12 14-15h10m-13 3h20v17M43 37l3 16"/><circle cx="38" cy="25" r="6"/>',
        ),
    }
    one, two = geometry[name]
    return (
        f'<details><summary>动作图解与示范</summary><figure><svg viewBox="0 0 250 91" role="img" aria-label="{e(tip)}">'
        f'<g fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round">{one}<g transform="translate(137 0)">{two}</g>'
        '<path d="M105 37h23m-6-5 6 5-6 5"/></g>'
        f'<g font-size="11" text-anchor="middle"><text x="52" y="85">{e(a)}</text><text x="189" y="85">{e(b)}</text></g></svg>'
        f'<figcaption>{e(tip)}</figcaption></figure><a href="{e(url)}">观看 {e(name)} 示范视频 ↗</a></details>'
    )


def chart(spec):
    points = spec["points"]
    good = [float(v) for _, v in points if isinstance(v, (int, float)) and math.isfinite(v)]
    title = e(spec["title"])
    if not good:
        return f"<figure><h3>{title}</h3><figcaption>该区间尚无可核实的数据。</figcaption></figure>"
    lo, hi = min(good), max(good)
    if lo == hi:
        margin = max(abs(hi) * 0.03, 0.5)
        lo -= margin
        hi += margin

    def xy(i, v):
        return 43 + i * 255 / max(len(points) - 1, 1), 81 - (v - lo) / (hi - lo) * 53

    def fmt(v):
        return str(round(v, 1)).removesuffix(".0")

    marks = []
    prev = None
    for i, (label, value) in enumerate(points):
        if value is None:
            prev = None
            continue
        x, y = xy(i, value)
        if prev:
            marks.append(
                f'<path d="M{prev[0]:.1f} {prev[1]:.1f}L{x:.1f} {y:.1f}" stroke="currentColor" stroke-width="2.5"/>'
            )
        marks.append(
            f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3.5" fill="var(--ink)"><title>{e(label)} · {e(fmt(value))} {e(spec["unit"])}</title></circle>'
        )
        prev = (x, y)
    values = "、".join(f"{label} {fmt(v)}" for label, v in points if v is not None)
    return (
        f'<figure><h3>{title}</h3><svg class="chart" viewBox="0 0 314 108" role="img" aria-label="{e(values)}">'
        f'<path d="M40 27h260M40 81h260" stroke="var(--axis)"/><text x="1" y="31">{fmt(hi)}</text><text x="1" y="84">{fmt(lo)}</text>'
        + "".join(marks)
        + f'<text x="40" y="102">{e(points[0][0])}</text><text x="300" text-anchor="end" y="102">{e(points[-1][0])}</text></svg>'
        f"<figcaption>{e(spec['note'])} · {e(spec['unit'])} · 有记录 {len(good)} 次</figcaption></figure>"
    )


def plan_html(p, label=""):
    label = f'<p class="preview-label">{e(label)}</p>' if label else ""
    head = f"<h2>{e(p['day'])} · {e(p['split'])}{'' if p['split'] == '休息' else '日'}</h2>"
    if not p["moves"]:
        return (
            '<section class="section">' + label + head + f"<p>{e(p.get('reason', '主动恢复'))}</p></section>"
        )
    cards = []
    primary_sets = {}
    for m in p["moves"]:
        guide = guide_for(m)
        for muscle in guide.primary:
            primary_sets[muscle] = primary_sets.get(muscle, 0) + m["sets"]
        unit = m["unit"]
        weight = "自重" if unit == "自重" else f"{m['weight']:g} {unit}"
        if m.get("assistance"):
            weight = "辅助 " + weight
        warm = "，".join(f"{s['weight']:g} {unit} × {s['reps']} 次" for s in m.get("warmup", []))
        upper = m.get("upper", m["reps"])
        rules = f"各组都能稳定完成 {upper} 次，且末组仍有余力时，"
        if m.get("increment") and not m.get("assistance") and p.get("week", 0) not in (7, 8):
            rules += f"加 {m['increment']:g} {unit}，回到每组 {m.get('floor', m['reps'])} 次。"
        else:
            rules += "记录余力，结合下次恢复情况复核负荷。"
        cards.append(
            f'<article class="card move"><h3>{e(m["name"])}</h3><div class="load">{e(weight)}</div><strong>{m["sets"]} 组 × {m["reps"]} 次</strong> · 休 {m["rest"]} 秒'
            + (f"<p>热身　{e(warm)}</p>" if warm else "")
            + f'<p><strong>主练肌群</strong>　{e("、".join(guide.primary) or "原处方未注明")}</p>'
            + f'<p><strong>协同肌群</strong>　{e("、".join(guide.secondary) or "未单列")}</p>'
            + f'<p><strong>动作要点</strong>　{e(guide.cue or "原处方未注明")}</p>'
            + f'<p><strong>易错点与纠正</strong>　{e(guide.mistake or "原处方未注明")}</p>'
            + f'<p class="history muted">{e(m.get("last", "上次表现待核实"))}</p>'
            + (f'<p>{e(m["adjust"])}</p>' if m.get("adjust") else "")
            + f'<small>{e(rules)}</small>{technique(m["name"])}</article>'
        )
    coverage = ""
    if primary_sets:
        groups = "、".join(f"{e(muscle)} {count} 组" for muscle, count in primary_sets.items())
        coverage = (
            f'<div class="coverage"><h3>本堂肌群覆盖</h3><p>{groups}</p>'
            '<p class="muted">按各动作的主练肌群计工作组，同一组可练到多个部位。协同与稳定肌群见各动作卡。</p></div>'
        )
    return (
        '<section class="section">'
        + label
        + head
        + f"<p>第 {e(p.get('week', '?'))} 周 · {e(p.get('phase', ''))} · {e(p.get('duration', ''))}</p>"
        + f'<p>{e(p.get("reason", ""))}</p>' + coverage + '<div class="grid">'
        + "".join(cards)
        + "</div></section>"
    )


def nutrition_html(data, kind):
    if data["items"]:
        note = f"已登记 {data['items']} 项食物。"
    else:
        note = "当天尚无餐食明细，饮水单独核对。"
    if data.get("coverage") == "partial":
        note += "你已说明有漏记，以下按已登记的部分计算。"
    cards = []
    for row in data["rows"]:
        goal, actual, unit = row["goal"], row["actual"], e(row["unit"])

        def fmt(v):
            return f"{v:,.1f}".removesuffix(".0")

        target = f"{fmt(goal['value'])} {unit}" if goal else "目标待同步"
        amount = f"{fmt(actual)} {unit}" if actual is not None else "待登记"
        card = f'<article><h3>{e(row["name"])}</h3><div class="amount">{amount}</div><small>当日目标　{target}</small>'
        if "percent" in row:
            pct = row["percent"]
            delta = row["delta"]
            diff = (
                "正好达到目标值"
                if delta == 0
                else f"比目标{'多' if delta > 0 else '少'} {fmt(abs(delta))} {unit}"
            )
            state = "当日进度" if kind == "daily" else row["status"]
            card += f'<div class="track" aria-hidden="true"><span style="width:{min(100, pct):g}%"></span></div><div class="state">{pct:g}% · {e(state)}</div><small>{diff}</small>'
        if goal:
            source = (
                "沿用最近有效目标"
                if goal["fallback"]
                else "训记单日目标"
                if goal["single"]
                else "训记区间内当日目标"
            )
            card += f"<small>{source} · {e(goal['source'])}<br>读取于 {e(goal['fetched'][:16].replace('T', ' '))}</small>"
        cards.append(card + "</article>")
    title = "今天的饮食目标" if kind == "daily" else "当日营养目标完成情况"
    guidance = ""
    if kind == "nightly" and data.get("advice"):
        food_note = f"<p>{e(data['food_note'])}</p>" if data.get("food_note") else ""
        guidance = (
            '<h3 class="meal-heading">今晚和下一餐怎么吃</h3>'
            + food_note
            + "".join(f"<p>{e(line)}</p>" for line in data["advice"])
        )
    return (
        f'<section class="section"><h2>{title}</h2><p>{e(data["day"])} · {e(note)}</p>'
        + '<div class="nutrition">'
        + "".join(cards)
        + '</div><p class="muted">热量目标按蛋白质、碳水每克 4 kcal 和脂肪每克 9 kcal 折算，摄入热量取训记食物登记合计。'
        + "热量在目标 ±5%、三大营养素在 ±10% 以内计为达到范围。饮水以达到目标量为准。</p>"
        + guidance
        + "</section>"
    )


def render(kind, day, cutoff, doc):
    headline = doc.get("headline") or TITLES[kind]
    parts = [
        f'<header><div class="dateline">{e(day)}　/　教练{TITLES[kind]}</div><h1>{e(headline)}</h1><p>{e(doc.get("lead", ""))}</p></header>'
    ]
    if doc.get("metrics"):
        parts.append(
            '<div class="metrics">'
            + "".join(
                f'<div class="card"><small>{e(k)}</small><div class="value">{e(v)}</div></div>'
                for k, v in doc["metrics"]
            )
            + "</div>"
        )
    if doc.get("nutrition") and kind == "nightly":
        parts.append(nutrition_html(doc["nutrition"], kind))
    if doc.get("plan"):
        same = doc.get("next_split")
        coincides = same and same["day"] == doc["plan"]["day"] and same["split"] == doc["plan"]["split"]
        label = (
            "明日预览 · 同时是下一个同课型训练日"
            if coincides
            else ("明日训练预览" if kind == "nightly" else "今日训练安排")
        )
        parts.append(plan_html(doc["plan"], label))
        if same and not coincides:
            parts.append(plan_html(same, "下一个" + same["split"] + "日预览 · 临时休息时顺延"))
    if not doc.get("plan") and doc.get("next_split"):
        same = doc["next_split"]
        parts.append(plan_html(same, "下一个" + same["split"] + "日预览 · 临时休息时顺延"))
    if doc.get("nutrition") and kind != "nightly":
        parts.append(nutrition_html(doc["nutrition"], kind))
    sections = doc.get("sections", [])
    charts = doc.get("charts", [])
    displayed = set()
    for s in sections:
        body = [f'<section class="section"><h2>{e(s["title"])}</h2>']
        body.extend("<p>" + e(t) + "</p>" for t in s.get("paragraphs", []))
        if s.get("items"):
            body.append("<ul>" + "".join("<li>" + e(t) + "</li>" for t in s["items"]) + "</ul>")
        for label, url in s.get("links", []):
            if urlsplit(url).scheme == "https":
                body.append(f'<p><a href="{e(url)}">{e(label)} ↗</a></p>')
        related = [
            (i, c) for i, c in enumerate(charts) if i not in displayed and c.get("section") == s["title"]
        ]
        if related:
            body.append('<div class="grid">' + "".join(chart(c) for i, c in related) + "</div>")
            displayed.update(i for i, c in related)
        parts.append("".join(body) + "</section>")
    remaining = [c for i, c in enumerate(charts) if i not in displayed]
    if remaining:
        parts.append(
            '<section class="section"><h2>数据趋势</h2><div class="grid">'
            + "".join(chart(c) for c in remaining)
            + "</div></section>"
        )
    if doc.get("calendar"):
        parts.append(
            '<section class="section"><h2>接下来七天</h2><div class="calendar">'
            + "".join(
                f'<div class="slot {"rest" if d["split"] == "休息" else ""}"><small>{e(d["day"][5:])}</small><b>{e(d["split"])}</b></div>'
                for d in doc["calendar"]
            )
            + "</div></section>"
        )
        for slot in doc["calendar"]:
            if slot.get("plan"):
                parts.append(
                    f'<details class="weekly-plan"><summary>{e(slot["day"])} · {e(slot["split"])}日动作</summary>'
                    + plan_html(slot["plan"]) + "</details>"
                )
    for name in doc.get("techniques", []):
        if name in MEDIA:
            parts.append(f'<section class="section"><h3>{e(name)}</h3>{technique(name)}</section>')
    parts.append(f'<footer class="muted">数据截至 {e(cutoff)}（北京时间）</footer>')
    embedded = (
        json.dumps(doc, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )
    return (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="color-scheme" content="light dark">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<meta http-equiv="Content-Security-Policy" content="default-src \u0027none\u0027; style-src \u0027unsafe-inline\u0027; img-src data:; base-uri \u0027none\u0027; form-action \u0027none\u0027">'
        f"<title>{e(day)} · {e(TITLES[kind])}</title><style>{CSS}</style></head><body><main>"
        + "".join(parts)
        + f'</main><script type="application/json" id="coach-content">{embedded}</script></body></html>\n'
    )
