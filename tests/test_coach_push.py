from datetime import datetime, timedelta
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from coach_push import Bark, PushService, slot_advice
from coach_reports import publish
from xunji import SHANGHAI


class PushTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        folder = Path(self.tmp.name)
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE health_device(slot INTEGER, token_hash TEXT)")
        self.db.execute("INSERT INTO health_device VALUES(1,'paired')")
        self.db.commit()
        self.service = PushService(SimpleNamespace(chat=Mock(), report_folder=folder))
        self.service.schema(self.db)
        self.device = {"reports": True, "replies": True, "meals": False}
        self.now = datetime(2020, 11, 27, 12, 30, tzinfo=SHANGHAI)
        self.enterContext(patch("review.day_now", return_value=self.now.date()))
        self.service.server.chat.inspect.return_value = {"online": True, "messages": [{"id":"old","role":"coach"}]}

    def tick(self):
        row = self.db.execute("SELECT * FROM bark_subscriptions").fetchone()
        self.service.tick(self.db, row, self.now)

    def test_paired_alerts_baseline_delivery_restart_and_opt_out(self):
        with self.assertRaises(PermissionError):
            self.service.register(self.db, "someone-else", self.device)
        with self.assertRaises(ValueError):
            self.service.register(self.db, "paired", {**self.device, "account": "nobody"})
        self.assertFalse(self.service.register(self.db, "paired", self.device)["enabled"])
        transport = self.service.provider = Mock()
        self.tick()
        transport.send.assert_not_called()
        publish(self.db, "daily", self.now.date(), {"lead":"私人报告内容"}, self.now.isoformat(), "new",
                self.service.server.report_folder)
        self.service.server.chat.inspect.return_value["messages"].append({"id":"new","role":"coach","text":"私人教练原文"})
        self.tick()
        self.tick()
        self.assertEqual(transport.send.call_count, 2)
        for call, url in zip(transport.send.call_args_list, ("foodnote://report?kind=daily&day=2020-11-27", "foodnote://coach")):
            self.assertNotIn("私人", str(call))
            self.assertEqual(call.args[-1], url)
        # Registering again, or restarting the worker, keeps its cursors.
        self.service.register(self.db, "paired", {**self.device, "replies": False})
        self.service.server.chat.inspect.return_value["messages"].append({"id":"later","role":"coach"})
        self.tick()
        self.service.register(self.db, "paired", self.device)
        self.tick()
        self.assertEqual(transport.send.call_count, 2)

    def test_first_registration_captures_reply_cursor_without_hiding_next_reply(self):
        self.service.provider = Mock()
        result = self.service.register(self.db, "paired", self.device)
        self.assertTrue(result["enabled"])
        self.service.provider.send.assert_not_called()
        self.service.server.chat.inspect.return_value["messages"].append({"id": "after-register", "role": "coach"})
        self.tick()
        self.service.provider.send.assert_called_once()
        changes = self.db.total_changes
        self.tick()
        self.assertEqual(self.db.total_changes, changes)

    def test_bark_packet_collapse_id_icon_and_device_error(self):
        device_key = "test_" + "Qz" * 11
        icon = "https://raw.githubusercontent.com/account/bark-icon/" + "1" * 40 + "/icons/foodnote.png"
        provider = Bark("https://api.day.app/" + device_key, icon)
        provider.http = Mock()
        answer = BytesIO(b'{"code":200}')
        answer.status = 200
        provider.http.open.return_value = answer
        dest = "foodnote://meal-progress?day=2020-11-27&slot=1930"
        provider.send("event", "饭点", "蛋白质 20 g", dest)
        request = provider.http.open.call_args.args[0]
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.full_url, "https://api.day.app/push")
        self.assertNotIn(device_key, request.full_url)
        self.assertEqual(json.loads(request.data), {
            "device_key": device_key, "group": "foodnote", "title": "饭点", "body": "蛋白质 20 g",
            "url": dest, "icon": icon, "id": sha256(b"event").hexdigest(),
        })
        provider.http.open.side_effect = HTTPError(request.full_url, 400, "rejected", {}, BytesIO(b"bad device"))
        with self.assertRaisesRegex(OSError, "Bark") as error:
            provider.send("event", "饭点", "蛋白质 20 g", dest)
        self.assertNotIn(device_key, str(error.exception))
        self.assertFalse(provider.available)

    def test_slots_requery_at_mealtime_and_skip_met_targets(self):
        client = Mock(db=self.db)
        client.owner.return_value = "owner"
        totals = dict(totalCal=1700, totalProtein=100, totalCarb=180, totalFat=50, totalWater=1500)
        client.read.return_value = {"days":[{"datestr":"2020-11-27", "totals":totals, "foods":{}}]}
        goals = [("2020-11-27", k, v, "", 1) for k,v in dict(protein=120, carb=220, fat=60, water=2000).items()]
        with patch("nutrition_goals.history", return_value=goals):
            self.assertIsNone(slot_advice(client, self.now, .5))
            late = slot_advice(client, self.now, 1)
            self.assertIn("蛋白质", late)
            self.assertIn("蛋白质 20 g", late)
            self.assertIn("豆腐", late)
            self.assertIn("饮水", late)
            client.read.assert_called_with("food", {"start_date":"2020-11-27","end_date":"2020-11-27","include_detail":True}, refresh=True)
            client.read.return_value = {"days":[]}
            self.assertIn("还没有今天的餐食登记", slot_advice(client, self.now, .2))
        self.service.provider = Mock()
        self.now = self.now.replace(hour=17, minute=0)
        with patch("coach_push.Client", return_value=client), patch("coach_push.read_keys"), patch("coach_push.guide_path"), patch("coach_push.slot_advice", return_value="原味酸奶") as advice:
            account = "1" * 64
            client.owner.return_value = account
            self.service.register(self.db, "paired", {**self.device, "meals": True, "account": account})
            self.tick()
            self.tick()
            self.assertEqual(advice.call_count, 1)
            self.assertEqual(self.service.provider.send.call_count, 1)
            self.assertEqual(self.service.provider.send.call_args.args[-1], "foodnote://meal-progress?day=2020-11-27&slot=1700")
            self.now += timedelta(hours=1)
            self.tick()
            self.assertEqual(advice.call_count, 1)
