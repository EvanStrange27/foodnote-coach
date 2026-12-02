import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from coach_reports import publish, read_report, reports_page
from coaching import briefing, set_coverage
from review import train_query
from xunji import Client, XunjiError, open_store


class ReportTests(unittest.TestCase):
    def test_original_retry_revision_conflict_and_paging(self):
        day = date(2020, 11, 22)
        cutoff = "2020-11-22T09:00:00+08:00"
        with TemporaryDirectory() as tmp, closing(sqlite3.connect(":memory:")) as db:
            folder = Path(tmp)
            def put(kind, text, base):
                return publish(db, kind, day, text, cutoff, base, folder)
            first = put("daily", "计划", "new")
            self.assertEqual(put("daily", "计划", "new"), first)
            self.assertNotEqual(put("daily", "训练改到晚上", first["version"]), first)
            with self.assertRaises(XunjiError):
                put("daily", "过时的建议", first["version"])
            latest = read_report("daily", day, folder)
            self.assertIn("训练改到晚上", latest["html"])
            put("weekly", "本周观察", "new")
            (folder / "个人笔记.md").write_text("私人", encoding="utf-8")
            (folder / "日报-2026-99-12.md").write_text("草稿", encoding="utf-8")
            known = {}
            for more in (True, False):
                page = reports_page({"known": known}, folder, page_size=1)
                self.assertEqual(page["more"], more)
                row, = page["reports"]
                known[row["kind"] + "/" + row["day"]] = row["version"]
            self.assertEqual(reports_page({"known": known}, folder), {"reports": [], "more": False})

    def test_briefing_retains_cache_source_and_unknown_days_when_offline(self):
        day = date(2020, 11, 22)
        with TemporaryDirectory() as tmp, patch("xunji.PRIVATE", Path(tmp)), patch("coaching.PRIVATE", Path(tmp)), \
             patch("coaching.published", return_value=[]), patch("coaching.read_report", return_value=None), \
             patch("coaching.day_now", return_value=day), patch("review.day_now", return_value=day), \
             closing(open_store()) as db:
            c = Client({"training": "test-training", "food": "test-food", "body": "test-body"}, db)
            yesterday = date(2020, 11, 21)
            with patch.object(c, "post", return_value={"trains": []}):
                c.read("training", train_query(yesterday))
            set_coverage(db, yesterday, "partial")
            with patch.object(c, "post", side_effect=XunjiError("offline")):
                data = briefing(c, day, refresh=True)
            self.assertTrue(data["weekly_due"])
            self.assertEqual(data["window"], ["2020-11-15", "2020-11-21"])
            self.assertEqual(data["training"], {"2020-11-21": []})
            self.assertIsNotNone(data["sources"]["training 2020-11-21"]["cached_at"])
            self.assertIsNone(data["weights"])
            self.assertEqual(data["meal_coverage"], {"2020-11-21": "partial"})
