from contextlib import closing
from datetime import date, datetime
from http.client import HTTPSConnection
import importlib.util
import json
from pathlib import Path
import sqlite3
import ssl
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from uuid import uuid4

from health_receiver import Pairing, create_server, identity
from coach_reports import publish
from health_sync import apply_batch, compare_nutrition, paired_week, schema, token_hash
from review import food_section
from xunji import SHANGHAI


DAY = "2025-03-08"
TOKEN = "b" * 64


def batch(revision, value=None, workouts=None):
    metrics = {} if value is None else {"water": {"value": value, "source": "训记"}}
    return {"revision": revision, "timezone": "Asia/Shanghai",
            "days": [{"day": DAY, "metrics": metrics, "workouts": workouts or []}]}


class HealthSyncTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        schema(self.db)
        self.pairing = Pairing(True)
        self.pairing.pair(self.db, {"code": self.pairing.code, "deviceToken": TOKEN})
        self.digest = token_hash(TOKEN)

    def test_retry_replacement_and_deletion(self):
        first = batch(1, 300)
        self.assertEqual(apply_batch(self.db, self.digest, first), {"revision": 1})
        apply_batch(self.db, self.digest, first)
        apply_batch(self.db, self.digest, batch(2, 450))
        self.assertEqual(apply_batch(self.db, self.digest, first), {"revision": 2})
        body = self.db.execute("SELECT body FROM health_days").fetchone()[0]
        self.assertEqual(json.loads(body)["metrics"]["water"]["value"], 450)
        with self.assertRaises(ValueError):
            apply_batch(self.db, self.digest, batch(4))
        with self.assertRaises(PermissionError):
            apply_batch(self.db, "other", batch(3))
        apply_batch(self.db, self.digest, batch(3))
        body, = self.db.execute("SELECT body FROM health_days").fetchone()
        self.assertEqual(json.loads(body)["metrics"], {})

    def test_same_pair_can_retry_another_client_cannot_claim_used_qr(self):
        self.pairing.pair(self.db, {"code": self.pairing.code, "deviceToken": TOKEN})
        with self.assertRaises(PermissionError):
            self.pairing.pair(self.db, {"code": self.pairing.code, "deviceToken": "a" * 64})
        self.pairing.expires = 0
        with self.assertRaises(PermissionError):
            self.pairing.pair(self.db, {"code": self.pairing.code, "deviceToken": TOKEN})

    def test_invalid_batch_rolls_back(self):
        invalid = batch(1, 200)
        invalid["days"] += [{"day": "2025-03-09", "metrics": {"steps": {"value": True, "source": "watch"}}, "workouts": []}]
        with self.assertRaises(ValueError):
            apply_batch(self.db, self.digest, invalid)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM health_days").fetchone()[0], 0)
        self.assertEqual(self.db.execute("SELECT revision FROM health_device").fetchone()[0], 0)
        tz = batch(1, 200)
        tz["timezone"] = "UTC"
        with self.assertRaises(ValueError):
            apply_batch(self.db, self.digest, tz)

    def test_china_midnight_and_matching_workout(self):
        start, end = "2025-03-07T16:10:00Z", "2025-03-07T17:10:00Z"
        w = dict(id=str(uuid4()), type="力量", start=start, end=end, minutes=60, source="手表", avgHR=110)
        apply_batch(self.db, self.digest, batch(1, 300, [w]))
        ms = lambda t: int(datetime.fromisoformat(t).timestamp() * 1000)
        d = date.fromisoformat(DAY)
        train = [(d, {"trains": [{"title": "推日", "start": ms(start), "end": ms(end)}]})]
        result = "\n".join(paired_week(self.db, d, d, train))
        self.assertIn("饮水 300 mL", result)
        self.assertEqual(result.count("平均心率 110"), 1)
        self.assertNotIn("Apple 健康训练明细", result)
        self.assertEqual(datetime.fromisoformat(start).astimezone(SHANGHAI).date(), d)

    def test_native_water_only_and_nested_food_records(self):
        day = {"datestr": DAY, "date": 1741363200000, "totals": {"totalWater": 180, "totalCal": 0},
               "foods": {"records": [], "water": {"limit": 2000, "values": [{"value": 180, "timestamp": 1741383000000}]}}}
        result = "\n".join(food_section({"days": [day]}))
        self.assertIn("饮水 180 mL，共 1 笔", result)
        self.assertIn("摄入未知", result)
        self.assertNotIn("0 kcal", result)
        day["foods"]["records"].append(dict(name="鸡蛋", amount=50, unit="g", meal_type="lunch",
                                          ntr=dict(cal=140, protein=12, fat=10, carb=1)))
        self.assertIn("共 70 kcal", "\n".join(food_section({"days": [day]})))

    def test_zero_health_nutrients_on_water_only_day_are_not_food_intake(self):
        packet = batch(1, 300)
        packet["days"][0]["metrics"]["energy"] = {"value": 0, "source": "训记"}
        apply_batch(self.db, self.digest, packet)
        d = date.fromisoformat(DAY)
        report = "\n".join(paired_week(self.db, d, d, [], {}))
        self.assertIn("实际摄入未知", report)
        self.assertIn("饮水 300 mL", report)
        self.assertNotIn("膳食能量 0 kcal", report)

    def test_macro_derived_energy_and_unrelated_source(self):
        totals = {"totalCal": 263, "totalCarb": 25, "totalFat": 10, "totalProtein": 15}
        metrics = {k: {"value": v, "source": "训记"} for k, v in dict(energy=250, carbs=25, fat=10, protein=15).items()}
        good = compare_nutrition(totals, metrics)
        self.assertTrue(good["三大营养素吻合"])
        self.assertEqual(good["按宏量折算kcal"], 250)
        self.assertIn("折算值吻合", good["能量核对"])
        metrics["energy"]["value"] = 263
        self.assertIn("食物库合计吻合", compare_nutrition(totals, metrics)["能量核对"])
        metrics["protein"]["source"] = "其他 App"
        self.assertIsNone(compare_nutrition(totals, metrics)["三大营养素吻合"])

    @unittest.skipUnless(importlib.util.find_spec("cryptography"), "TLS 依赖见 requirements-health.txt")
    def test_local_tls_receiver_pair_auth_replay_and_correction(self):
        with TemporaryDirectory() as temp:
            path = Path(temp)
            cert, pin = identity(path, "127.0.0.1")
            self.assertEqual(identity(path, "127.0.0.1")[1], pin)
            connect = lambda: sqlite3.connect(path / "fixture.sqlite")
            pairing = Pairing(True)
            folder = path / "reports"
            with create_server("127.0.0.1", 0, cert, pairing, database=connect, report_folder=folder) as server:
                thread = Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    def post(route, body, auth=None):
                        context = ssl.create_default_context(cafile=str(cert))
                        with closing(HTTPSConnection("127.0.0.1", server.server_port, context=context, timeout=4)) as conn:
                            conn.request("POST", route, json.dumps(body).encode(), {} if auth is None else {"Authorization": "Bearer " + auth})
                            response = conn.getresponse()
                            return response.status, json.loads(response.read())
                    self.assertEqual(post("/v1/summaries", batch(1), TOKEN)[0], 401)
                    self.assertEqual(post("/v1/reports", {"known": {}}, TOKEN)[0], 401)
                    self.assertEqual(post("/v1/pair", {"code": pairing.code, "deviceToken": TOKEN}), (200, {"paired": True}))
                    from hashlib import sha256
                    pair_tag = sha256(("alerts/" + sha256(TOKEN.encode()).hexdigest()).encode()).hexdigest()
                    registration = {"pair": pair_tag, "token": "cd" * 32, "reports": True, "replies": True, "meals": False}
                    self.assertEqual(post("/v1/notifications", registration, TOKEN), (200, {"enabled": False, "meals": False}))
                    prefs = {"reports": True, "replies": True, "meals": True, "account": "1" * 64}
                    self.assertEqual(post("/v1/notifications", prefs, TOKEN),
                                     (200, {"provider": "local", "enabled": False, "meals": False}))
                    self.assertEqual(post("/v1/summaries", batch(1, 300), TOKEN), (200, {"revision": 1}))
                    self.assertEqual(post("/v1/summaries", batch(1, 300), TOKEN), (200, {"revision": 1}))
                    self.assertEqual(post("/v1/summaries", batch(2), TOKEN), (200, {"revision": 2}))
                    self.assertEqual(post("/v1/summaries", batch(4), TOKEN)[0], 400)
                    day = date.fromisoformat(DAY)
                    with closing(connect()) as db:
                        first = publish(db, "daily", day, "训练建议", DAY + "T09:00:00+08:00", "new", folder)
                        self.assertEqual(post("/v1/reports", {"known": {}}, TOKEN), (200, {"reports": [first], "more": False}))
                        known = {"known": {"daily/" + DAY: first["version"]}}
                        self.assertEqual(post("/v1/reports", known, TOKEN)[1]["reports"], [])
                        revised = publish(db, "daily", day, "更新了训练安排", DAY + "T12:00:00+08:00", first["version"], folder)
                        self.assertEqual(post("/v1/reports", known, TOKEN)[1]["reports"], [revised])
                finally:
                    server.shutdown()
                    thread.join(5)


if __name__ == "__main__":
    unittest.main()
