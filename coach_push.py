"""Deliver paired food and coach notifications through Bark."""
from contextlib import closing
from datetime import datetime
from hashlib import sha256
import json
import re
import sqlite3
from threading import Event, Lock, Thread
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, build_opener

from coach_reports import published, report_path
from xunji import PRIVATE, SHANGHAI, Client, NoRedirect, XunjiError, encode, guide_path, read_keys

SLOTS = ((8, 0, .20, "早餐"), (11, 0, .50, "午餐"), (17, 0, .80, "晚餐"), (19, 30, 1., "晚间加餐"))
KINDS = {"daily": "日报", "nightly": "睡前报告", "weekly": "周报"}


def slot_advice(client, now, fraction):
    from nutrition_goals import NUTRIENTS, history, limits, numeric
    from review import food_query, water_amount

    day = now.date()
    response = client.read("food", food_query(day, day), refresh=True)
    entry = next((d for d in response["days"] if (d.get("datestr") or d.get("date")) == str(day)), {})
    targets = {key: value for _, key, value, _, _ in history(client.db, client.owner("food"), day)}
    targets.update(limits(entry))
    if all(k in targets for k in ("protein", "carb", "fat")):
        targets["energy"] = 4 * (targets["protein"] + targets["carb"]) + 9 * targets["fat"]
    actual = {k: numeric((entry.get("totals") or {}).get(field)) for k, (_, _, field) in NUTRIENTS.items()}
    water = water_amount(entry)[0]
    if water is not None:
        actual["water"] = water
    if not entry:
        if not targets:
            return None
        return f"截至 {now:%H:%M}，训记还没有今天的餐食登记。若这餐还没吃，可选燕麦配牛奶，或米饭配鱼和蔬菜。"
    gaps = {}
    for key, value in actual.items():
        if value is None or key not in targets:
            continue
        target = targets[key] * fraction
        lower = 1 if key == "water" else .95 if key == "energy" else .90
        if value + 1e-8 < target * lower:
            gaps[key] = target - value
    if not gaps:
        return None
    choices = []
    if "carb" in gaps:
        choices.append("一根香蕉或一小碗燕麦" if now.hour in (8, 19) else "半碗熟米饭")
    if "protein" in gaps:
        choices.append("一杯原味高蛋白酸奶" if now.hour in (8, 19) else "一份鱼肉或豆腐")
    if "fat" in gaps:
        choices.append("一小把原味坚果")
    if "energy" in gaps and not choices:
        choices.append("一小碗燕麦配牛奶")
    foods = "、".join(choices)
    amounts = []
    for key, gap in gaps.items():
        name, unit, _ = NUTRIENTS[key]
        amount = f"{gap:.1f}".removesuffix(".0") if unit == "g" else f"{gap:.0f}"
        amounts.append(f"{name} {amount} {unit}")
    text = f"按 {now:%H:%M} 的登记，到这餐的累计目标还差" + "、".join(amounts) + "。"
    if foods:
        text += ("下一餐可以替换为" if actual["energy"] is not None and targets.get("energy") and
                 actual["energy"] >= targets["energy"] * .95 else "可选") + foods + "。"
    return text + (f"可先喝约 {min(250, round(gaps['water']))} mL 水。" if "water" in gaps else "")


class Bark:
    endpoint = "https://api.day.app/push"

    def __init__(self, url, icon=None):
        match = re.fullmatch(r"https://api\.day\.app/([A-Za-z0-9_-]{16,128})/?", url)
        if not match:
            raise ValueError("Bark 设备地址格式有误。")
        if icon and not re.fullmatch(r"https://raw\.githubusercontent\.com/[\w.-]+/[\w.-]+/[0-9a-f]{40}/[\w./-]+\.png", icon):
            raise ValueError("自定义图标需要指向 GitHub 固定提交的公开 PNG 地址。")
        self.device_key = match[1]
        self.icon = icon
        self.http = build_opener(NoRedirect())
        self.available = True

    @classmethod
    def load(cls, path):
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return cls(data["url"], data.get("icon"))

    def send(self, event_id, title, body, destination):
        packet = {"device_key": self.device_key, "title": title, "body": body,
                  "id": sha256(event_id.encode()).hexdigest(), "group": "foodnote",
                  "url": destination}
        if self.icon:
            packet["icon"] = self.icon
        request = Request(self.endpoint, data=encode(packet).encode("utf-8"), method="POST",
                          headers={"Content-Type": "application/json; charset=utf-8", "User-Agent": "FoodNote"})
        try:
            with self.http.open(request, timeout=8) as response:
                result = json.loads(response.read(16_384))
                if response.status == 200 and result.get("code") == 200:
                    return
        except HTTPError as exc:
            with exc:
                reply = exc.read(4096).lower()
            if exc.code in (400, 401, 403, 404, 410) or b"baddevicetoken" in reply or b"unregistered" in reply:
                self.available = False
                raise OSError("Bark 未接受该设备配置。") from None
        except (ValueError, OSError, AttributeError):
            pass
        raise OSError("Bark 暂未确认通知。")


def test_bark():
    bark = Bark.load(PRIVATE / "coach-bark.json")
    day = datetime.now(SHANGHAI).date()
    bark.send("foodnote/setup-test", "食记通知测试", "轻点打开今天的进食进度。",
              "foodnote://meal-progress?" + urlencode({"day": day}))


class PushService:
    def __init__(self, server):
        self.server = server
        self.stop = Event()
        self.provider = None
        self.modified = None
        self.thread = None
        self.delivery = Lock()

    def start(self):
        self.thread = Thread(target=self.run, daemon=True, name="coach-notifications")
        self.thread.start()

    @staticmethod
    def schema(db):
        db.execute("""CREATE TABLE IF NOT EXISTS bark_subscriptions(
            device TEXT PRIMARY KEY, prefs TEXT NOT NULL, seen TEXT NOT NULL)""")

    @staticmethod
    def food_matches(db, account):
        if not account:
            return False
        try:
            return Client(read_keys(guide_path()), db).owner("food") == account
        except (OSError, ValueError, XunjiError):
            return False

    def register(self, db, digest, data):
        if not isinstance(data, dict):
            raise ValueError("通知设置格式有误。")
        if "token" in data:  # Builds which still try to register an APNs token use local notifications.
            return {"enabled": False, "meals": False}
        prefs = {key: data.get(key) for key in ("reports", "replies", "meals")}
        account = data.get("account", "")
        if not all(type(value) is bool for value in prefs.values()) or (
            not isinstance(account, str) or (account and not re.fullmatch(r"[0-9a-f]{64}", account))
        ):
            raise ValueError("通知偏好或饮食账号格式有误。")
        prefs["account"] = account
        with db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM health_device WHERE slot=1 AND token_hash=?", (digest,)).fetchone():
                raise PermissionError
            prior = db.execute("SELECT prefs,seen FROM bark_subscriptions WHERE device=?", (digest,)).fetchone()
            if not prior or json.loads(prior[0]) != prefs:
                prev, seen = (json.loads(prior[0]), json.loads(prior[1])) if prior else ({}, {})
                if prefs["reports"] and not prev.get("reports"):
                    for kind in KINDS:
                        seen.pop("reports/" + kind, None)
                if prefs["replies"] and not prev.get("replies"):
                    seen.pop("replies", None)
                db.execute("INSERT OR REPLACE INTO bark_subscriptions VALUES(?,?,?)",
                           (digest, encode(prefs), encode(seen)))
            db.execute("DELETE FROM bark_subscriptions WHERE device!=?", (digest,))
        provider = self.provider
        ready = provider is not None and provider.available
        if ready:
            required = ({"reports/" + kind for kind in KINDS} if prefs["reports"] else set())
            if prefs["replies"]:
                required.add("replies")
            cursor = db.execute("SELECT seen FROM bark_subscriptions WHERE device=?", (digest,)).fetchone()
            if cursor and required.difference(json.loads(cursor[0])):
                with self.delivery:
                    row = db.execute("SELECT * FROM bark_subscriptions WHERE device=?", (digest,)).fetchone()
                    if row and required.difference(json.loads(row["seen"])):
                        self.tick(db, row, datetime.now(SHANGHAI), baseline=True)
        return {"provider": "bark" if ready else "local", "enabled": ready,
                "meals": ready and prefs["meals"] and self.food_matches(db, account)}

    def run(self):
        while not self.stop.is_set():
            try:
                self.load_provider()
                if self.provider and self.provider.available:
                    with self.delivery, closing(self.server.open_database()) as db:
                        row = db.execute("""SELECT b.* FROM bark_subscriptions b JOIN health_device h
                                            ON h.token_hash=b.device AND h.slot=1""").fetchone()
                        if row:
                            self.tick(db, row, datetime.now(SHANGHAI))
            except (OSError, ValueError, KeyError, TypeError, XunjiError, sqlite3.Error):
                # Continue to check for new reports and food after a transient read failure.
                pass
            self.stop.wait(20)

    def load_provider(self):
        path = PRIVATE / "coach-bark.json"
        modified = path.stat().st_mtime_ns if path.is_file() else None
        if modified == self.modified:
            return
        self.provider = None
        if modified is not None:
            try:
                self.provider = Bark.load(path)
            except (ValueError, KeyError, TypeError):
                pass
        self.modified = modified

    def tick(self, db, row, now, baseline=False):
        prefs, seen = json.loads(row["prefs"]), json.loads(row["seen"])

        def event(key, topic, title, body, url, *, deliver=True, initial=False):
            if seen.get(topic) == key or (baseline and topic in seen):
                return
            valid = db.execute("""SELECT 1 FROM bark_subscriptions b JOIN health_device h ON b.device=h.token_hash
                                  WHERE h.slot=1 AND b.device=? AND b.prefs=?""", (row["device"], row["prefs"])).fetchone()
            if not valid:
                return
            if not baseline and deliver and (initial or topic in seen):
                if not self.provider.available:
                    return
                try:
                    self.provider.send(topic + "/" + key, title, body, url)
                except OSError:
                    return
            seen[topic] = key
            with db:
                db.execute("UPDATE bark_subscriptions SET seen=? WHERE device=? AND prefs=?",
                           (encode(seen), row["device"], row["prefs"]))

        files = published(self.server.report_folder)
        for kind, title in KINDS.items():
            last = next((d for d, k in files if k == kind), None)
            version = sha256(report_path(kind, last, self.server.report_folder).read_bytes()).hexdigest() if last else ""
            event(f"{last}/{version}", "reports/" + kind, title + "已更新", "点开食记阅读教练报告。",
                  "foodnote://report?" + urlencode({"kind": kind, "day": last}),
                  deliver=bool(prefs["reports"] and last and (now.date() - last).days in (0, 1)))
        if prefs["replies"]:
            snapshot = self.server.chat.inspect(db)
            if snapshot["online"]:
                last = next((m for m in reversed(snapshot["messages"]) if m["role"] == "coach"), {})
                event(last.get("id", ""), "replies", "教练回复了你", "点开食记查看回复。",
                      "foodnote://coach", deliver=bool(last))
        if not baseline and prefs["meals"] and prefs["account"]:
            for hour, minute, fraction, name in SLOTS:
                slot = f"{hour:02d}{minute:02d}"
                event_id = f"{now.date()}/{slot}"
                if seen.get("meals") == event_id or not 0 <= now.hour * 60 + now.minute - hour * 60 - minute < 10:
                    continue
                client = Client(read_keys(guide_path()), db)
                if client.owner("food") != prefs["account"]:
                    return
                advice = slot_advice(client, now, fraction)
                event(event_id, "meals", name + "前的摄入提醒", advice or "",
                      "foodnote://meal-progress?" + urlencode({"day": now.date(), "slot": slot}),
                      deliver=bool(advice), initial=True)
