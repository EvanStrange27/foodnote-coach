from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch
from uuid import uuid4

from coach_editions import build, publish_edition, revise_feedback
from coach_reports import content, migrate, publish, read_report
from health_sync import merged_workouts, receive_workouts, schema as health_schema
from report_view import plan_html, render
from training_cycle import calendar, store_feedback
from training_history import backfill, matches, sessions
from training_templates import commit, compare_moves, movelist, native_prescription, prepare
from xunji import Client, SHANGHAI, XunjiError, XunjiRejected, open_store

DAY = date(2026, 2, 9)
EVENING = DAY - timedelta(days=1)
MOVE = {
    "name": "划船",
    "sets": 2,
    "reps": 8,
    "weight": 12,
    "unit": "kg",
    "rest": 90,
    "upper": 10,
    "increment": 2,
    "warmup": [{"weight": 5, "reps": 6}],
}
PROGRAM = {
    "start": str(DAY),
    "templates": {
        k: [dict(MOVE, name=name)] for k, name in zip(("推", "拉", "腿"), ("卧推", "划船", "分腿蹲"))
    },
}
NOW = datetime.combine(DAY, datetime.min.time(), tzinfo=SHANGHAI).replace(hour=9)
PLAN = {"day": str(DAY), "split": "推", "moves": [dict(MOVE)], "week": 1}


class CoachCase(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        private = patch("xunji.PRIVATE", self.folder)
        private.start()
        self.addCleanup(private.stop)
        self.db = open_store()
        self.addCleanup(self.db.close)
        self.client = Client({"training": "training-a", "templates": "template-a"}, self.db)
        official = patch("training_templates.catalog_names", return_value={"划船", "卧推", "分腿蹲"})
        official.start()
        self.addCleanup(official.stop)

    def data(self, day):
        return {
            "day": str(day),
            "profile": {"coaching": {"program": PROGRAM}, "target_kg": 65},
            "weights": [],
            "archive": {"checked_days": 1, "sessions": 0, "first_session": None, "gaps": []},
            "health": {},
            "food": {},
            "meal_coverage": {},
            "sources": {},
            "cutoff": datetime.combine(day, datetime.min.time(), tzinfo=SHANGHAI)
            .replace(hour=21)
            .isoformat(),
        }

    def test_exercise_guide_on_archived_card_and_custom_weekly_prescriptions(self):
        archived = dict(PLAN, moves=[dict(MOVE, name="面拉")])
        card = plan_html(archived)
        self.assertIn("三角肌后束 2 组", card)
        self.assertIn("绳端分向脸的两侧", card)
        self.assertIn("易错点与纠正", card)

        data = self.data(DAY)
        coaching = data["profile"]["coaching"]
        coaching["exercise_card_guidance"] = True
        override = dict(
            MOVE, name="教练自选动作", primary_muscles=["主练部位", "主练部位"],
            secondary_muscles=["协同部位"], cue="先<稳住>", common_mistake="避免摆动，控制回程。",
        )
        coaching["program"] = dict(PROGRAM, templates={s: [dict(override)] for s in ("推", "拉", "腿")})
        weekly = build(self.client, "weekly", DAY, data)
        self.assertEqual(len(weekly["calendar"]), 7)
        training = [slot for slot in weekly["calendar"] if slot["split"] != "休息"]
        self.assertTrue(all(slot["plan"]["day"] == slot["day"] for slot in training))
        self.assertTrue(all("plan" not in s for s in weekly["calendar"] if s["split"] == "休息"))
        html = render("weekly", DAY, "2026-02-09 09:00", weekly)
        self.assertEqual(html.count('<details class="weekly-plan">'), len(training))
        self.assertEqual(html.count("主练部位 2 组"), len(training))
        self.assertIn("先&lt;稳住&gt;", html)
        self.assertIn("协同部位", html)

        rest = {"day": str(DAY), "split": "休息", "moves": []}
        shifted = build(self.client, "weekly", DAY, data, {"weekly_plans": {str(DAY): rest}})
        self.assertEqual([s["split"] for s in shifted["calendar"][:4]], ["休息", "推", "拉", "腿"])
        self.assertEqual(shifted["calendar"][1]["plan"]["day"], str(DAY + timedelta(days=1)))

        del coaching["program"]["templates"]["推"][0]["common_mistake"]
        with self.assertRaisesRegex(XunjiError, "教练自选动作"):
            build(self.client, "daily", DAY, data)

    def test_coverage_hides_selected_dates_before_limiting_the_list(self):
        data = self.data(DAY)
        gaps = [{"day": str(DAY - timedelta(days=n)), "error": "接口截断"} for n in range(9)]
        data["archive"]["gaps"] = gaps.copy()
        data["profile"]["coaching"]["hidden_report_gap_dates"] = [gaps[0]["day"]]
        for kind in ("daily", "nightly", "weekly"):
            doc = build(self.client, kind, DAY, data)
            coverage = next(s for s in doc["sections"] if s["title"] == "资料覆盖")
            notice = next(p for p in coverage["paragraphs"] if p.startswith("历史待补明细"))
            self.assertNotIn(gaps[0]["day"], notice)
            self.assertIn(gaps[8]["day"], notice)
        self.assertEqual(data["archive"]["gaps"], gaps)
        data["archive"]["gaps"] = gaps[:1]
        doc = build(self.client, "daily", DAY, data)
        self.assertNotIn("历史待补明细", str(doc["sections"]))

    def test_feedback_preview_midnight_morning_and_missed_class(self):
        c = self.client
        night = publish_edition(c, "nightly", EVENING, self.data(EVENING), {}, "new", self.folder)
        self.assertNotIn("plan", content(night))
        self.assertIn("question", content(night))
        morning = build(c, "daily", DAY, self.data(DAY))
        self.assertEqual(morning["plan"]["day"], str(DAY))
        self.assertIn("尚未收到", str(morning["sections"]))
        store_feedback(c, EVENING, "还在练", pending=True)
        pending = revise_feedback(c, EVENING, self.data(EVENING), EVENING, self.data, self.folder)
        self.assertNotIn("plan", content(pending[0]))
        change = {**PLAN, "reason": "明天时间较少，保留两个正式组。"}
        store_feedback(c, EVENING, "明天只有四十五分钟", override=change, event="message1")
        store_feedback(c, EVENING, "明天只有四十五分钟", override=change, event="message1")
        received = revise_feedback(c, EVENING, self.data(EVENING), DAY, self.data, self.folder)
        self.assertEqual(len(received), 1)
        self.assertEqual(content(received[0])["plan"], change)
        later = dict(self.data(EVENING), cutoff=NOW.isoformat())
        replay = revise_feedback(c, EVENING, later, DAY, self.data, self.folder)
        self.assertEqual(replay[0]["version"], received[0]["version"])
        self.assertIsNone(read_report("daily", DAY, self.folder))
        daily = publish_edition(c, "daily", DAY, self.data(DAY), {}, "new", self.folder)
        self.assertEqual(content(daily)["plan"], change)
        updated = {**change, "moves": [dict(MOVE, weight=10)]}
        store_feedback(c, EVENING, "再轻一档", override=updated)
        both = revise_feedback(c, EVENING, self.data(EVENING), DAY, self.data, self.folder)
        self.assertEqual([content(r)["plan"] for r in both], [updated, updated])
        self.assertEqual(calendar(c, PROGRAM, DAY + timedelta(days=1))[0]["split"], "推")
        for i, k in enumerate(("推", "拉", "腿")):
            store_feedback(c, DAY + timedelta(days=i), "已训练", completed=k)
        self.assertEqual(calendar(c, PROGRAM, DAY + timedelta(days=3), 2)[0]["split"], "休息")
        self.assertEqual(calendar(c, PROGRAM, DAY + timedelta(days=4))[0]["split"], "推")

    def test_early_feedback_waits_for_nightly_and_corrected_completion_replaces_stale_plan(self):
        c = self.client
        tomorrow = DAY + timedelta(days=1)
        early = dict(self.data(DAY), cutoff=NOW.replace(hour=17).isoformat())
        switched = {**PLAN, "day": str(tomorrow), "split": "腿"}
        store_feedback(c, DAY, "觉得到明天可以练腿", override=switched)
        self.assertEqual(revise_feedback(c, DAY, early, DAY, self.data, self.folder), [])
        evening = publish_edition(c, "nightly", DAY, self.data(DAY), {"plan": switched}, "new", self.folder)
        self.assertEqual(content(evening)["plan"]["split"], "腿")
        store_feedback(c, DAY, "今天临时休了，明天按原顺序", completed="休息")
        (night,) = revise_feedback(c, DAY, self.data(DAY), DAY, self.data, self.folder)
        self.assertEqual(content(night)["plan"]["split"], "推")

    def test_native_warmup_readback_and_confirmed_repair(self):
        from copy import deepcopy
        publish(self.db, "daily", DAY, {"plan": PLAN}, NOW.isoformat(), "new", self.folder)
        catalog = {"templates": [], "template_versions": {}}
        expected = movelist(PLAN)
        calls = []
        def api(action, payload, **kwargs):
            if action == "templates":
                return deepcopy(catalog)
            up = payload["upserts"][0]
            calls.append(up)
            if len(calls) == 1:
                self.assertIn("movements", up)
                group = deepcopy(up["movements"][0]["sets"])
                group[0].pop("setType")
                native = [{"key": "row", "label": "划船", "sets": group}]
                data = {"name": up["name"], "movement": native, "rules": {"row": {"weightIncrement": 2}}}
            else:
                self.assertEqual(up["base_version"], 1)
                data = deepcopy(up)
            data["template_id"] = "tid"
            catalog.update(templates=[data], template_versions={"tid": len(calls)})
            return {"applied": [{"template_id": "tid", "data": data}]}
        with patch.object(self.client, "post", side_effect=api):
            draft = prepare(self.client, DAY, self.folder, NOW)
            accepted = commit(self.client, draft["id"], True, self.folder, NOW)
            receipt = accepted["receipt"]
            self.assertFalse(receipt["verified"])
            self.assertIn("划船 第 1 组 · 组类型：预览 热身组，训记 普通组。", receipt["differences"])
            repair = prepare(self.client, DAY, self.folder, NOW)["receipt"]["repair_id"]
            self.assertEqual(repair, receipt["repair_id"])
            self.assertEqual(len(calls), 1)
            with self.assertRaises(XunjiError):
                commit(self.client, repair, False, self.folder, NOW)
            fixed = commit(self.client, repair, True, self.folder, NOW)
            self.assertTrue(fixed["receipt"]["verified"])
            self.assertEqual(calls[-1]["rules"], {"row": {"weightIncrement": 2}})
            self.assertEqual(compare_moves(expected, calls[-1]["movement"])[0], [])
            self.assertEqual(commit(self.client, repair, True, self.folder, NOW)["state"], "done")
            self.assertEqual(len(calls), 2)
            next_up = native_prescription(expected, catalog["templates"])
            self.assertEqual(next_up["movement"][0]["sets"][0]["setType"], "热")
            self.assertNotIn("setType", next_up["movement"][0]["sets"][1])
            self.assertEqual(next_up["rules"]["row"]["weightIncrement"], 2)
            changed = deepcopy(next_up["movement"])
            changed[0]["sets"][1]["weight"] = "18"
            changed[0]["sets"][2]["reps"] = "8.5"
            issues, automatic = compare_moves(expected, changed)
            self.assertIsNone(automatic)
            self.assertIn("第 2 组 · 重量", issues[0])
            self.assertIn("第 3 组 · 次数", issues[1])

    def test_two_clients_one_confirmation_and_stale_draft(self):
        c = self.client
        daily = publish(self.db, "daily", DAY, {"plan": PLAN}, NOW.isoformat(), "new", self.folder)
        with self.assertRaises(XunjiError):
            prepare(c, DAY, self.folder, NOW - timedelta(hours=12))
        with self.assertRaises(XunjiError):
            prepare(c, DAY, self.folder, NOW - timedelta(minutes=1))
        remote = {"folder": {}, "folder_deleted": False, "templates": [], "template_versions": {}}
        start, release = Event(), Event()
        calls = []

        def post(client, action, payload, **kwargs):
            if action == "templates":
                return dict(remote)
            self.assertEqual(action, "save_template")
            calls.append(payload)
            start.set()
            release.wait(4)
            up = payload["upserts"][0]
            remote.update(templates=[dict(up, template_id="t1")], template_versions={"t1": 1})
            return {"applied": [{"template_id": "t1", "data": up}]}

        with patch.object(Client, "post", post):
            a = prepare(c, DAY, self.folder, NOW)
            b = prepare(c, DAY, self.folder, NOW)
            self.assertEqual(a["id"], b["id"])
            with self.assertRaises(XunjiError):
                commit(c, a["id"], False, self.folder, NOW)

            def other():
                with closing(open_store()) as db:
                    return commit(Client(c.keys, db), a["id"], True, self.folder, NOW)

            with ThreadPoolExecutor(1) as pool:
                first = pool.submit(other)
                self.assertTrue(start.wait(3))
                try:
                    self.assertEqual(commit(c, b["id"], True, self.folder, NOW)["state"], "sending")
                finally:
                    release.set()
                self.assertTrue(first.result()["receipt"]["verified"])
            self.assertEqual(commit(c, a["id"], True, self.folder, NOW)["state"], "done")
            self.assertEqual(len(calls), 1)
            self.assertEqual(len(calls[0]["upserts"][0]["movements"][0]["sets"]), 3)
            p = {**PLAN, "moves": [dict(MOVE, weight=14)]}
            r = publish(self.db, "daily", DAY, {"plan": p}, NOW.isoformat(), daily["version"], self.folder)
            draft = prepare(c, DAY, self.folder, NOW)
            self.assertEqual(draft["summary"]["base_version"], 1)
            publish(self.db, "daily", DAY, {"plan": PLAN}, NOW.isoformat(), r["version"], self.folder)
            with self.assertRaises(XunjiError):
                commit(c, draft["id"], True, self.folder, NOW)
            self.assertEqual(len(calls), 1)

    def test_timeout_retries_same_mutation_and_conflict_needs_new_preview(self):
        c = self.client
        remote = {"templates": [], "template_versions": {}, "folder_deleted": False}
        calls = []

        def post(action, payload, **kw):
            if action == "templates":
                return remote
            calls.append(payload["mutation_id"])
            if len(calls) == 1:
                raise XunjiError("response lost")
            if len(calls) == 3:
                remote["template_versions"]["tid"] = 2
                raise XunjiRejected("version conflict")
            remote["templates"] = [dict(payload["upserts"][0], template_id="tid")]
            remote["template_versions"] = {"tid": 1}
            return {"applied": [{"template_id": "tid"}]}

        current = publish(self.db, "daily", DAY, {"plan": PLAN}, NOW.isoformat(), "new", self.folder)
        with patch.object(c, "post", side_effect=post):
            a = prepare(c, DAY, self.folder, NOW)
            with self.assertRaises(XunjiError):
                commit(c, a["id"], True, self.folder, NOW)
            self.assertEqual(prepare(c, DAY, self.folder, NOW)["state"], "unknown")
            self.assertEqual(commit(c, a["id"], True, self.folder, NOW)["state"], "done")
            self.assertEqual(calls[0], calls[1])
            publish(
                self.db,
                "daily",
                DAY,
                {"plan": {**PLAN, "moves": [dict(MOVE, weight=14)]}},
                NOW.isoformat(),
                current["version"],
                self.folder,
            )
            p = prepare(c, DAY, self.folder, NOW)
            with self.assertRaises(XunjiRejected):
                commit(c, p["id"], True, self.folder, NOW)
            q = prepare(c, DAY, self.folder, NOW)
            self.assertNotEqual(q["id"], p["id"])
            self.assertEqual(q["summary"]["base_version"], 2)

    def test_history_resumes_across_empty_days_and_failures(self):
        c = self.client
        visits = []

        def post(client, action, payload, **kw):
            d = payload["datestr"]
            visits.append(d)
            if d == str(EVENING) and visits.count(d) == 1:
                raise XunjiError("offline")
            trains = (
                [
                    {
                        "localid": 7,
                        "movements": [{"name": "卧推", "sets": [{"weight": 10, "reps": 8, "done": True}]}],
                    }
                ]
                if d == str(DAY)
                else []
            )
            return {"datestr": d, "trains": trains, "truncated": False}

        with patch.object(Client, "post", post):
            first = backfill(c, EVENING - timedelta(days=2), DAY, workers=1)
            self.assertEqual(first["unverified_days"], 1)
            second = backfill(c, EVENING - timedelta(days=2), DAY, workers=1)
            self.assertEqual(second["sessions"], 1)
            self.assertEqual(second["unverified_days"], 0)
            self.assertEqual(visits.count(str(DAY)), 1)
            self.assertTrue(sessions(c, DAY, DAY)[str(DAY)][0]["movements"][0]["sets"][0]["done"])

    def test_workout_fragments_and_health_archive_replay_deletion(self):
        health_schema(self.db)
        self.db.execute("INSERT INTO health_device VALUES(1,'test',0)")
        self.db.commit()
        start = NOW.timestamp()

        def workout(lo, hi):
            return dict(
                id=str(uuid4()),
                type="力量",
                source="训记",
                minutes=(hi - lo) / 60,
                start=datetime.fromtimestamp(start + lo, SHANGHAI).isoformat(),
                end=datetime.fromtimestamp(start + hi, SHANGHAI).isoformat(),
            )

        a, b, d = workout(-150, 300), workout(320, 1350), workout(4000, 4400)
        train = {"start": start * 1000, "end": (start + 3600) * 1000}
        self.assertEqual(matches([a, b, d], [train]), {a["id"]: 0, b["id"]: 0})
        strength = dict(train, movements=[{"name": "卧推", "sets": [{"done": True, "reps": 8}]}])
        self.assertFalse(matches([dict(a, type="跑步")], [strength]))
        msg = {"revision": 1, "workouts": [a, b, d], "deleted": []}
        self.assertEqual(receive_workouts(self.db, "test", msg), receive_workouts(self.db, "test", msg))
        data = {str(DAY): {"workouts": [a]}}
        merged_workouts(self.db, data, DAY, DAY)
        self.assertEqual(len(data[str(DAY)]["workouts"]), 3)
        receive_workouts(self.db, "test", {"revision": 2, "workouts": [], "deleted": [a["id"]]})
        merged_workouts(self.db, data, DAY, DAY)
        self.assertEqual(len(data[str(DAY)]["workouts"]), 2)

    def test_export_extends_lookback_and_merges_with_live_device(self):
        from apple_health import import_workouts
        from training_history import earliest
        from zipfile import ZipFile

        day = date(2016, 4, 12)
        xml = (
            '<HealthData><Workout workoutActivityType="HKWorkoutActivityTypeRunning" sourceName="手表" '
            'duration="20" durationUnit="min" startDate="2016-04-12 15:12:00 +0800" '
            'endDate="2016-04-12 15:33:00 +0800"><WorkoutStatistics type="HKQuantityTypeIdentifierHeartRate" '
            'unit="count/min" average="130" maximum="142"/></Workout><Workout/></HealthData>'
        )
        path = self.folder / "health.zip"
        with ZipFile(path, "w") as archive:
            archive.writestr("apple_health_export/export.xml", xml)
        for _ in range(2):
            result = import_workouts(self.db, path)
            self.assertEqual((result["workouts"], result["invalid"]), (1, 1))
        self.assertEqual(earliest(self.db, DAY), day)
        initial = {}
        merged_workouts(self.db, initial, day, day)
        (sample,) = initial[str(day)]["workouts"]
        self.assertEqual((sample["minutes"], sample["avgHR"]), (20, 130))
        native = dict(sample, id=str(uuid4()), source="手表 · com.apple.health")
        health_schema(self.db)
        with self.db:
            self.db.execute("INSERT INTO health_device VALUES(1,'test',0)")
        receive_workouts(self.db, "test", {"revision": 1, "workouts": [native], "deleted": []})
        merged = {}
        merged_workouts(self.db, merged, day, day)
        self.assertEqual(merged[str(day)]["workouts"], [native])
        receive_workouts(self.db, "test", {"revision": 2, "workouts": [], "deleted": [native["id"]]})
        import_workouts(self.db, path)
        merged = {}
        merged_workouts(self.db, merged, day, day)
        self.assertFalse(merged.get(str(day), {}).get("workouts"))
        self.assertEqual(earliest(self.db, DAY), DAY)

    def test_deload_only_once_and_progression_requires_controlled_sets(self):
        from training_cycle import set_targets

        def compute(target, last, weight, reps, difficulty=None):
            actual = {
                "difficulty": difficulty,
                "sets": [{"done": True, "weight": weight, "reps": reps, "unit": "kg"}] * 3,
            }
            m = dict(MOVE, sets=3, weight=40, increment=2.5, upper=12)
            set_targets(m, actual, str(DAY + timedelta(days=last)), DAY, DAY + timedelta(days=target), True)
            return m

        self.assertEqual(compute(4, 0, 40, 12)["weight"], 40)
        increased = compute(4, 0, 40, 12, "normal")
        self.assertEqual((increased["weight"], increased["reps"]), (42.5, 8))
        first = compute(42, 38, 40, 6, "normal")
        self.assertEqual((first["weight"], first["sets"], first["reps"]), (32.5, 2, 12))
        self.assertEqual(compute(46, 42, 32.5, 12, "normal")["weight"], 32.5)

    def test_html_migration_escapes_user_text_and_embeds_offline_graph(self):
        legacy = self.folder / f"日报-{DAY}.md"
        legacy.write_text("## 原来\n今天有反馈。", encoding="utf-8")
        self.assertEqual(len(migrate(self.db, self.folder)), 1)
        self.assertFalse(migrate(self.db, self.folder))
        old = read_report("daily", DAY, self.folder)
        new = publish(
            self.db,
            "daily",
            DAY,
            {
                "lead": "<img onerror=bad()>",
                "charts": [
                    {
                        "title": "示例",
                        "unit": "次",
                        "points": [["A", 0], ["B", None], ["C", 3]],
                        "note": "记录",
                    }
                ],
            },
            NOW.isoformat(),
            old["version"],
            self.folder,
        )
        self.assertNotIn("<img onerror=", new["html"])
        self.assertIn("<svg", new["html"])
        self.assertIn("Content-Security-Policy", new["html"])


if __name__ == "__main__":
    unittest.main()
