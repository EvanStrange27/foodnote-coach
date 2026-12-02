import gzip
import io
import json
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

from apple_health import health_sources
from entries import body_draft, commit, food_draft, get_draft
from review import food_query, food_section, train_query, weight_section
import xunji


DAY = date(2025, 6, 14)
FOOD = {"id": 72, "name": "测试食物", "ntr": {"cal": 250, "protein": 10, "carb": 30, "fat": 9},
        "units": [], "uniquekey": "catalog-item-72"}


class EntryWorkflowTests(unittest.TestCase):
    def setUp(self):
        tempdir = TemporaryDirectory()
        self.addCleanup(tempdir.cleanup)
        guard = patch.object(xunji, "PRIVATE", Path(tempdir.name))
        guard.start()
        self.addCleanup(guard.stop)
        self.db = xunji.open_store()
        self.addCleanup(self.db.close)
        self.c = xunji.Client({"food": "fixture-food-credential", "body": "fixture-body-credential",
                              "search": "fixture-search-credential", "training": "fixture-train-credential"}, self.db)

    def food(self):
        self.c.post = Mock(return_value={"foods": [FOOD]})
        preview = food_draft(self.c, DAY, "lunch", [("测试", "72", 40)])
        self.assertEqual(preview["合计营养"]["cal"], 100)
        self.assertEqual([c.args[0] for c in self.c.post.call_args_list], ["search"])
        return preview["草稿"]

    def test_food_confirmation_receipt_and_duplicate(self):
        draft = self.food()
        receipt = {"foods": [{"id": 321}]}
        self.c.post = Mock(return_value=receipt)
        self.assertEqual(commit(self.c, draft), receipt)
        self.assertEqual(commit(self.c, draft), receipt)
        self.c.post.assert_called_once()
        action, payload = self.c.post.call_args.args
        self.assertEqual(action, "save_food")
        self.assertEqual(payload["client_request_id"], draft)
        self.assertEqual(payload["foods"][0]["ntr"]["cal"], 250)
        self.assertEqual(payload["foods"][0]["amount"], 40)
        self.assertIs(payload["dry_run"], False)

    def test_lost_response_keeps_unknown_and_blocks_replay(self):
        draft = self.food()
        self.c.post = Mock(side_effect=xunji.XunjiError("连接中断"))
        with self.assertRaises(xunji.XunjiError):
            commit(self.c, draft)
        self.assertEqual(get_draft(self.c, draft)["state"], "unknown")
        with self.assertRaises(xunji.XunjiError):
            commit(self.c, draft)
        self.c.post.assert_called_once()

    def test_entire_meal_has_one_draft_and_request(self):
        second = dict(FOOD, id=73, name="另一种食物", uniquekey="catalog-item-73")
        self.c.post = Mock(return_value={"foods": [FOOD, second]})
        draft = food_draft(self.c, DAY, "lunch", [("测试", "72", 40), ("测试", "73", "20")])
        self.assertEqual(draft["合计营养"]["cal"], 150)
        self.c.post = Mock(return_value={"foods": [{"id": 111}, {"id": 222}]})
        commit(self.c, draft["草稿"])
        self.c.post.assert_called_once()
        self.assertEqual(len(self.c.post.call_args.args[1]["foods"]), 2)

    def test_body_server_preview_and_changed_original(self):
        old = {"records": [{"datestr": DAY.isoformat(), "type": "weight", "value": 70}]}
        self.c.post = Mock(side_effect=[old, {"summary": {"update": 1}}])
        summary = body_draft(self.c, DAY, "weight", 71.5)
        request = self.c.post.call_args_list[1].args[1]
        self.assertTrue(request["dry_run"])
        self.assertNotIn("confirmed", request)
        self.assertEqual(summary["原值"], 70)
        self.assertEqual(summary["训记预检"], {"update": 1})
        self.c.post = Mock(return_value={"records": [{"datestr": DAY.isoformat(), "type": "weight", "value": 72}]})
        with self.assertRaisesRegex(xunji.XunjiError, "原记录"):
            commit(self.c, summary["草稿"])
        self.assertEqual(self.c.post.call_args.args[0], "body")
        self.assertEqual(self.c.post.call_count, 1)
        self.c.post = Mock(side_effect=[old, {"updated": 1}])
        commit(self.c, summary["草稿"])
        self.assertEqual(self.c.post.call_args.args[0], "save_body")
        applied = self.c.post.call_args.args[1]
        self.assertTrue(applied["confirmed"])
        self.assertIs(applied["dry_run"], False)
        self.assertEqual(applied["records"], request["records"])
        self.assertEqual(applied["client_request_id"], request["client_request_id"])

    def test_cache_separates_modes_and_invalidates_after_write(self):
        self.c.post = Mock(return_value={"trains": []})
        for full in (False, False, True):
            self.c.read("training", train_query(DAY, full))
        self.assertEqual(self.c.post.call_count, 2)
        with self.db:
            self.c.invalidate("training")
        self.c.read("training", train_query(DAY))
        self.assertEqual(self.c.post.call_count, 3)

    def test_account_rotation_does_not_replay_pending_drafts(self):
        draft = self.food()
        self.c.keys["food"] = "fixture-other-credential"
        with self.assertRaises(xunji.XunjiError):
            commit(self.c, draft)

    def test_actual_wire_shape_with_gzip_and_search_credential(self):
        response = io.BytesIO(gzip.compress(json.dumps({"success": True, "res": {"foods": []}}).encode()))
        response.status = 200
        self.c.http.open = Mock(return_value=response)
        self.assertEqual(self.c.post("search", {"keyword": "米饭"}), {"foods": []})
        req = self.c.http.open.call_args.args[0]
        self.assertEqual(req.full_url, xunji.API + "/open_agent/food/search_gzip")
        self.assertEqual(req.get_header("Authorization"), "Bearer " + self.c.keys["search"])
        self.assertEqual(json.loads(req.data), {"keyword": "米饭"})


class ReviewTests(unittest.TestCase):
    def test_sparse_weights_do_not_become_a_weekly_trend(self):
        records = [{"datestr": d, "type": "weight", "value": v, "unit": "kg"}
                   for d, v in (("2025-06-05", 74.2), ("2025-06-14", 74.8))]
        result = "\n".join(weight_section({"records": records}, date(2025, 5, 18), DAY, {"target_kg": 80}))
        self.assertIn("还差 5.2 kg", result)
        self.assertNotIn("差值", result)

    def test_missing_nutrition_is_not_counted_as_zero(self):
        self.assertIn("摄入量未知", " ".join(food_section({"days": []})))
        items = [dict(FOOD, amount=40, unit="g"), dict(FOOD, amount=1, unit="碗")]
        result = "\n".join(food_section({"days": [{"date": DAY.isoformat(), "meals": {"lunch": items}}]}))
        self.assertIn("1/2 项，共 100 kcal", result)
        self.assertIn("蛋白质 4.0 g", result)

    @patch("review.day_now", return_value=date(2024, 2, 29))
    def test_food_query_calendar_limits(self, _):
        food_query(date(2023, 2, 28), date(2024, 5, 29))
        with self.assertRaises(xunji.XunjiError):
            food_query(date(2023, 2, 27), date(2024, 5, 29))

    def test_health_export_keeps_sources_separate_and_lists_nested_references(self):
        fields = 'type="HKQuantityTypeIdentifierDietaryWater" startDate="2025-06-13 17:00:00 +0000"'
        record = f'<Record {fields} sourceName="快捷指令"/>'
        xml = f'<HealthData>{record}<Correlation>{record}</Correlation><Record {fields} sourceName="其他来源"/></HealthData>'
        with TemporaryDirectory() as folder:
            archive = Path(folder) / "health.zip"
            with ZipFile(archive, "w") as z:
                z.writestr("apple_health_export/导出.xml", xml)
            report = health_sources(archive, DAY, DAY)
        self.assertIn("| 饮水 | 快捷指令 | 1 | 1 | 1 | 2025-06-14 |", report)
        self.assertIn("| 饮水 | 其他来源 | 1 | 0 | 1 | 2025-06-14 |", report)


if __name__ == "__main__":
    unittest.main()
