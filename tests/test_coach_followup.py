from datetime import timedelta
from pathlib import Path
import re
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from uuid import uuid4

from coach_chat import CoachChat
from coach_editions import publish_edition, revise_feedback
from coach_markdown import readable, rich_text
from coach_reports import content, restyle
from nutrition_goals import (
    comparison,
    evening_foods,
    evening_suggestions,
    history,
    limits,
    observe_weight,
    pending_refresh,
    recorded_food,
    refresh_target,
    remember,
)
from report_view import render
from training_cycle import prescription, store_feedback
from xunji import Client, XunjiError, open_store
import test_training_coach as fixtures


class FollowupTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        private = patch("xunji.PRIVATE", self.folder)
        private.start()
        self.addCleanup(private.stop)
        self.db = open_store()
        self.addCleanup(self.db.close)
        self.client = Client({"training": "test", "food": "testfood"}, self.db)
        self.day = fixtures.DAY
        self.program = fixtures.PROGRAM

    def record(self, day, values, stamp, single=True):
        query = dict(start_date=str(day if single else day - timedelta(days=2)), end_date=str(day))
        remember(self.db, "user", query, {"days": [dict(datestr=str(day), foods={"limits": values})]}, stamp)
        self.db.commit()

    def test_date_specific_goals_historical_snapshot_priority_and_no_future(self):
        d = self.day
        earlier = d - timedelta(days=1)
        self.record(
            earlier,
            dict(protein=100, carb=195, fat=65, water={"limit": "2000", "values": [500]}),
            "2026-02-08T22:00",
        )
        self.record(d, dict(protein="182", carb="242", fat="81", water=0), "2026-02-09T07:00")
        self.record(d, dict(protein="182", carb="243", fat="81"), "2026-02-09T08:00", single=False)
        self.record(d, dict(protein="0", carb="NaN", fat=-1, water=None), "2026-02-09T08:30")
        self.record(d + timedelta(days=1), dict(water=9999), "2026-02-10T08:00")
        values = history(self.db, "user", d)
        prev = comparison(values, earlier - timedelta(days=1), {}, "unknown")
        self.assertFalse(any(r["goal"] for r in prev["rows"]))
        snapshot = comparison(values, d, {"items": [], "totals": dict(totalCal=0, totalWater=200)}, "unknown")
        rows = {r["key"]: r for r in snapshot["rows"]}
        self.assertEqual(rows["energy"]["goal"]["value"], 2425)
        self.assertIsNone(rows["energy"]["actual"])
        self.assertEqual(rows["water"]["percent"], 10)
        self.assertTrue(rows["water"]["goal"]["fallback"])
        self.assertEqual(rows["water"]["goal"]["source"], str(earlier))
        self.assertFalse(rows["carb"]["goal"]["fallback"])
        self.assertEqual(history(self.db, "other", d), [])
        self.assertEqual(limits({"foods": {"limits": {"water": {"values": [600]}, "protein": True}}}), {})

    def test_actual_energy_thresholds_and_partial_day_language(self):
        d = self.day
        self.record(d, dict(protein=182, carb=243, fat=81, water=2000), "2026-02-09T09:00")
        rows = history(self.db, "user", d)
        food = {
            "items": [{}],
            "totals": dict(
                totalCal=1690.69056, totalProtein=170.831, totalCarb=134.073, totalFat=52.843, totalWater=1200
            ),
        }
        result = comparison(rows, d, food, "partial")
        self.assertEqual([r["percent"] for r in result["rows"]], [69.6, 93.9, 55.2, 65.2, 60])
        self.assertEqual(result["rows"][1]["status"], "达到范围")
        self.assertEqual(result["rows"][0]["delta"], -738.31)
        html = render("nightly", d, "21:00", {"lead": "记录", "nutrition": result})
        self.assertIn("你已说明有漏记", html)
        self.assertIn("2,429 kcal", html)
        colors = re.findall(r"#[0-9a-fA-F]{6}(?![a-zA-Z0-9])", html)
        self.assertTrue(all(c[1:3] == c[3:5] == c[5:] for c in colors))
        for factor in (0.95, 1.05):
            food["totals"]["totalCal"] = 2429 * factor
            self.assertEqual(comparison(rows, d, food, "complete")["rows"][0]["status"], "达到范围")

    def test_evening_food_advice_uses_meals_and_goals_without_waiting_for_confirmation(self):
        day = self.day
        self.record(day, dict(protein=182, carb=243, fat=81, water=2000), "2026-02-09T21:00")
        items = [
            recorded_food("noon", dict(name="酱油炒饭", amount=282, unit="g", ntr={"carb": 19.1})),
            recorded_food("night", dict(name="牛肉", amount=180, unit="克", ntr={"protein": 17.1})),
        ]
        food = dict(
            items=items,
            totals=dict(totalCal=1690.7, totalProtein=170.8, totalCarb=134.1, totalFat=52.8, totalWater=1200),
        )
        compared = comparison(history(self.db, "user", day), day, food, "unknown")
        data = dict(self.data(day), food={str(day): food}, nutrition={str(day): compared})
        report = publish_edition(self.client, "nightly", day, data, {}, "new", self.folder)
        html = report["html"].split('<script type="application/json"')[0]
        for value in (
            "午餐的酱油炒饭（282 g）",
            "53.9 g 碳水",
            "晚餐的牛肉（180 克）",
            "30.8 g 蛋白质",
            "香蕉",
            "饮水",
            "明天",
            "你今天吃过的酱油炒饭",
        ):
            self.assertIn(value, html)
        for unwanted in ("完整性", "待确认", "先补录", "漏记", "确认记全"):
            self.assertNotIn(unwanted, html)
        self.assertEqual(compared["coverage"], "unknown")
        custom = {"nutrition_action": "今晚按食欲选一根香蕉。\n明天午餐加一份熟米饭。"}
        edited = publish_edition(self.client, "nightly", day, data, custom, report["version"], self.folder)
        self.assertIn("<p>今晚按食欲选一根香蕉。</p><p>明天午餐加一份熟米饭。</p>", edited["html"])

    def test_evening_advice_distinguishes_met_exceeded_missing_and_known_partial_intake(self):
        self.record(self.day, dict(protein=100, carb=200, fat=80, water=2000), "2026-02-09T21:00")
        history_rows = history(self.db, "user", self.day)
        items = [recorded_food("night", dict(name="面条", amount=1, unit="碗", ntr={"carb": 26}))]
        self.assertEqual(evening_foods(items), "今天吃过晚餐的面条（1 碗）。")
        totals = dict(totalCal=1920, totalProtein=100, totalCarb=200, totalFat=80, totalWater=2000)
        for energy, expected in ((1920, "已进入目标范围"), (2200, "已高于目标范围")):
            result = comparison(
                history_rows, self.day, dict(items=items, totals=dict(totals, totalCal=energy)), "unknown"
            )
            advice = "".join(evening_suggestions(result))
            self.assertIn(expected, advice)
            self.assertIn("明天早餐", advice)
            self.assertNotIn("今晚还", advice)
        partial = comparison(
            history_rows, self.day, dict(items=items, totals=dict(totals, totalCal=800)), "partial"
        )
        self.assertIn("只占当天的一部分", "".join(evening_suggestions(partial)))
        empty = comparison(history_rows, self.day, {"totals": {"totalWater": 1500}}, "unknown")
        html = render(
            "nightly", self.day, "21:00", {"nutrition": dict(empty, advice=evening_suggestions(empty))}
        )
        for value in ("当天尚无餐食明细", "1,500 mL", "现有数据不足以估算"):
            self.assertIn(value, html)
        self.assertNotIn("完整性", html)

    def test_health_sync_marks_weight_once_and_preserves_its_receipt(self):
        from health_sync import apply_batch, schema as health_schema

        health_schema(self.db)
        with self.db:
            self.db.execute("INSERT INTO health_device VALUES(1,'paired',0)")
        sample = {
            "day": str(self.day),
            "metrics": {"weight": {"value": 58, "source": "电子秤"}},
            "workouts": [],
        }
        payload = {"revision": 1, "timezone": "Asia/Shanghai", "days": [sample]}
        with patch("nutrition_goals.day_now", return_value=self.day):
            self.assertEqual(apply_batch(self.db, "paired", payload), {"revision": 1})
            self.assertIsNotNone(pending_refresh(self.db, self.day))
            with self.db:
                self.db.execute("DELETE FROM food_goal_refresh")
            self.assertEqual(apply_batch(self.db, "paired", dict(payload, revision=2)), {"revision": 2})
            self.assertIsNone(pending_refresh(self.db, self.day))
            sample["metrics"]["weight"]["value"] = 58.4
            self.assertEqual(apply_batch(self.db, "paired", dict(payload, revision=3)), {"revision": 3})
            self.assertIsNotNone(pending_refresh(self.db, self.day))

    def test_weight_refresh_survives_rate_limit_and_only_triggers_on_changes(self):
        d = self.day
        with patch("nutrition_goals.day_now", return_value=d), patch("review.day_now", return_value=d):
            with self.db:
                observe_weight(self.db, "Apple", str(d), 58)
            stamp = pending_refresh(self.db, d)
            self.client.read = Mock(
                side_effect=[
                    XunjiError("HTTP 429"),
                    {
                        "days": [
                            {
                                "datestr": str(d),
                                "foods": {"limits": dict(protein=180, carb=240, fat=80, water=2000)},
                            }
                        ]
                    },
                ]
            )
            refresh_target(self.client, d)
            self.assertEqual(pending_refresh(self.db, d), stamp)
            refresh_target(self.client, d)
            self.assertIsNone(pending_refresh(self.db, d))
            with self.db:
                observe_weight(self.db, "Apple", str(d), 58)
            self.assertIsNone(pending_refresh(self.db, d))
            with self.db:
                observe_weight(self.db, "Apple", str(d), 58.3)
            self.assertIsNotNone(pending_refresh(self.db, d))
            self.assertEqual(self.client.read.call_args.kwargs, {"refresh": True})

    def data(self, day):
        return fixtures.CoachCase.data(self, day)

    def test_same_split_moves_with_missed_training_and_is_consumed_once(self):
        d = self.day
        evening = d - timedelta(days=1)
        projected = d + timedelta(days=1)
        custom = dict(
            fixtures.PLAN,
            day=str(projected),
            split="拉",
            reason="握力反馈",
            moves=[dict(fixtures.MOVE, weight=9)],
        )
        store_feedback(self.client, evening, "握力先累", completed="拉", next_split=custom)
        night = publish_edition(self.client, "nightly", evening, self.data(evening), {}, "new", self.folder)
        doc = content(night)
        self.assertEqual(doc["plan"]["split"], "推")
        self.assertEqual(doc["next_split"], custom)
        store_feedback(self.client, d, "临时休息", completed="休息")
        self.assertEqual(prescription(self.client, self.program, projected)["split"], "推")
        store_feedback(self.client, projected, "完成推", completed="推")
        actual = projected + timedelta(days=1)
        daily = publish_edition(self.client, "daily", actual, self.data(actual), {}, "new", self.folder)
        self.assertEqual(content(daily)["plan"]["carried_from"], str(evening))
        self.assertEqual(content(daily)["plan"]["moves"][0]["weight"], 9)
        self.assertIn("复核后沿用", daily["html"])
        store_feedback(self.client, actual, "完成拉", completed="拉")
        store_feedback(self.client, actual + timedelta(days=1), "完成推", completed="推")
        later = prescription(self.client, self.program, actual + timedelta(days=2))
        self.assertNotIn("carried_from", later)
        self.assertNotEqual(later["moves"][0]["weight"], 9)
        revisions = restyle(self.db, self.folder)
        self.assertEqual(next(r["version"] for r in revisions if r["kind"] == "daily"), daily["version"])

    def test_tomorrow_rest_and_coincident_previews(self):
        d = self.day
        eve = d - timedelta(days=1)
        rest = {"day": str(d), "split": "休息", "moves": []}
        store_feedback(self.client, eve, "明天休息", completed="推", override=rest)
        doc = content(publish_edition(self.client, "nightly", eve, self.data(eve), {}, "new", self.folder))
        self.assertEqual(doc["plan"]["split"], "休息")
        self.assertEqual(doc["next_split"]["day"], str(d + timedelta(days=1)))
        plan = dict(fixtures.PLAN, reason="明天可以训练")
        store_feedback(self.client, eve, "改为明天练推", completed="推", override=plan)
        latest = revise_feedback(self.client, eve, self.data(eve), d, self.data, self.folder)[0]
        self.assertEqual(content(latest)["next_split"], plan)
        self.assertEqual(latest["html"].count('class="card move"'), 1)

    def test_ignore_restore_delete_are_individual_idempotent_and_never_dispatch(self):
        chat = CoachChat(lambda: self.db, resolve=lambda: ("binary", "thread"))
        chat.start = Mock()
        original = dict(id=str(uuid4()), text="旧原文", kind="nightly", day=str(self.day), feedback=True)
        other = dict(original, id=str(uuid4()), text="另一条")
        for doc in (original, other):
            chat.send(self.db, doc)
        with self.db:
            self.db.execute("UPDATE coach_messages SET state='error',error='发送失败'")
        chat.start.reset_mock()

        def action(kind, **kwargs):
            return dict(id=original["id"], operation_id=str(uuid4()), action=kind, **kwargs)

        ignore = action("ignore")
        self.assertEqual(chat.manage_failure(self.db, ignore)["state"], "ignored")
        restored = action("restore")
        self.assertEqual(chat.manage_failure(self.db, restored)["state"], "error")
        self.assertEqual(chat.manage_failure(self.db, ignore)["state"], "error")
        with self.assertRaises(ValueError):
            chat.manage_failure(self.db, action("delete"))
        delete = action("delete", confirmed=True)
        self.assertEqual(chat.manage_failure(self.db, delete)["state"], "deleted")
        self.assertEqual(chat.manage_failure(self.db, delete)["state"], "deleted")
        self.assertEqual(chat.manage_failure(self.db, restored)["state"], "deleted")
        self.assertEqual(
            chat.send(self.db, dict(original, retry=True, retry_id=str(uuid4())))["state"], "deleted"
        )
        self.assertEqual(
            tuple(
                self.db.execute(
                    "SELECT body,error,state FROM coach_messages WHERE id=?", (original["id"],)
                ).fetchone()
            ),
            ("", None, "deleted"),
        )
        self.assertEqual(
            self.db.execute("SELECT state FROM coach_messages WHERE id=?", (other["id"],)).fetchone()[0],
            "error",
        )
        chat.start.assert_not_called()
        with self.db:
            self.db.execute("UPDATE coach_messages SET state='sending' WHERE id=?", (other["id"],))
        self.assertEqual(
            chat.manage_failure(self.db, dict(action("delete", confirmed=True), id=other["id"]))["state"],
            "sending",
        )

    def test_external_writer_consumes_durable_submission_and_transient_interrupted_read(self):
        from coach_chat import RpcError

        chat = CoachChat(lambda: self.db, resolve=lambda: ("binary", "thread"))
        chat.start = Mock()
        uid = str(uuid4())
        doc = dict(id=uid, text="测试", kind="nightly", day=str(self.day), feedback=False)
        chat.send(self.db, doc)
        prompt = self.db.execute("SELECT body FROM coach_messages WHERE id=?", (uid,)).fetchone()[0]
        user = {"type": "userMessage", "id": uid, "content": [{"type": "text", "text": prompt}]}
        chat.thread = Mock(
            side_effect=[
                {"turns": []},
                {"turns": [{"id": "turn", "status": "interrupted", "items": [user]}]},
                {
                    "turns": [
                        {
                            "id": "turn",
                            "status": "completed",
                            "items": [
                                user,
                                {"type": "agentMessage", "phase": "final_answer", "text": "收到"},
                            ],
                        }
                    ]
                },
            ]
        )
        rpc = Mock()

        def call(method, params, *args):
            if method == "thread/queue/list":
                return {"data": []}
            if method == "thread/queue/add":
                return {"queuedSubmission": {"id": "entry", "clientUserMessageId": uid}}
            if method == "thread/resume":
                raise RpcError(method, -32600, "already has an active writer")
            self.fail(method)

        rpc.call.side_effect = call
        with patch("coach_chat.Rpc", return_value=rpc), patch("coach_chat.sleep"):
            chat.deliver(self.db, "binary", "thread", uid, prompt)
        self.assertEqual(
            tuple(
                self.db.execute(
                    "SELECT state,queue_id,turn_id FROM coach_messages WHERE id=?", (uid,)
                ).fetchone()
            ),
            ("done", "entry", "turn"),
        )
        self.assertEqual([c.args[0] for c in rpc.call.call_args_list].count("thread/queue/add"), 1)

    def test_chat_rich_text_and_individual_manual_retries(self):
        path = self.folder / "睡前报告-2020-11-22.html"
        raw = f"**工作组**\n\n- 第一项\n\n[看报告](<{path.as_posix()}>)\n\n<heartbeat>\n<automation_id>x</automation_id><decision>NOTIFY</decision></heartbeat>"
        html = rich_text(readable(raw, self.folder))
        self.assertIn("<strong>工作组</strong>", html)
        self.assertIn("<li>第一项", html)
        self.assertIn('href="bodycoach-report://nightly/2020-11-22"', html)
        self.assertNotIn("heartbeat", html)
        self.assertNotIn("private", html)
        attack = rich_text("[打开](javascript:alert) <script>hello</script> ![图](https://example.com/p.png)")
        self.assertNotIn("<script", attack)
        self.assertNotIn("<img", attack)
        self.assertNotIn('href="javascript:', attack)
        self.assertIn("<table>", rich_text("|一|二|\n|---|---|\n|甲|乙|"))
        chat = CoachChat(lambda: self.db, resolve=lambda: ("test", "thread"))
        chat.start = Mock()
        ids = [str(uuid4()) for _ in range(2)]
        docs = [
            dict(id=uid, text="旧留言" + str(i), day=str(self.day), kind="nightly", feedback=True)
            for i, uid in enumerate(ids)
        ]
        for doc in docs:
            chat.send(self.db, doc)
        with self.db:
            self.db.execute("UPDATE coach_messages SET state='error',error='旧错误'")
        self.assertEqual(chat.send(self.db, docs[0])["state"], "error")
        retry = dict(docs[0], retry=True, retry_id=str(uuid4()))
        self.assertEqual(chat.send(self.db, retry)["state"], "queued")
        with self.db:
            self.db.execute("UPDATE coach_messages SET state='error' WHERE id=?", (ids[0],))
        self.assertEqual(chat.send(self.db, retry)["state"], "error")
        self.assertEqual(
            self.db.execute("SELECT state,error FROM coach_messages WHERE id=?", (ids[1],)).fetchone()[1],
            "旧错误",
        )
