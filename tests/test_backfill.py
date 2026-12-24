import os, tempfile, json, unittest
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from unittest import mock

_tmp = tempfile.mkdtemp(prefix="autoposter-bf-")
os.environ["DATA_DIR"] = _tmp
os.environ["POSTING_ENABLED"] = "false"

from app import backfill, jobs, main, digest, quota

TZ = ZoneInfo("Europe/Madrid")

class SpacingTests(unittest.TestCase):
    def test_next_free_avoids_regular_slots_and_night(self):
        st = {"sent": []}
        t = backfill.next_free_time(st, "ru", datetime(2026, 12, 10, 10, 0, tzinfo=TZ), TZ)
        # 10:00 is 60 min before 11:00 regular -> pushed to 12:30
        self.assertEqual(t.strftime("%H:%M"), "12:30")
        late = backfill.next_free_time(st, "ru", datetime(2026, 12, 10, 22, 30, tzinfo=TZ), TZ)
        self.assertEqual(late.date().day, 11)
        self.assertGreaterEqual(late.time(), backfill.DAY_START)

    def test_daytime_window(self):
        self.assertFalse(backfill.in_daytime(datetime(2026, 12, 10, 3, 0, tzinfo=TZ)))
        self.assertTrue(backfill.in_daytime(datetime(2026, 12, 10, 13, 0, tzinfo=TZ)))
        self.assertFalse(backfill.in_daytime(datetime(2026, 12, 10, 22, 0, tzinfo=TZ)))

class QueueTests(unittest.TestCase):
    def setUp(self):
        p = backfill._p()
        if p.exists(): p.unlink()
        qp = quota._p()
        if qp.exists(): qp.unlink()

    def test_seed_is_idempotent(self):
        n1 = backfill.seed_from_file()
        n2 = backfill.seed_from_file()
        self.assertEqual(n1, 4)
        self.assertEqual(n2, 0)

    def test_quota_postpones_without_burning_attempts(self):
        backfill.add("en", "item-x", "t", "2026-12-10T14:00:00+01:00")
        def boom(lang, st, item_id):
            raise RuntimeError('openai chat/completions 429: {"code": "credit_balance_exhausted"}')
        now = datetime(2026, 12, 10, 14, 5, tzinfo=TZ)
        backfill.process({"sent": [], "used_items": {}}, TZ, now, boom)
        e = backfill.load()["entries"][0]
        self.assertEqual(e["status"], "queued")
        self.assertEqual(e["attempts"], 0)
        self.assertTrue(quota.is_blocked(now))
        self.assertGreater(quota.blocked_until(now), now)

    def test_already_used_item_is_skipped(self):
        backfill.add("ru", "item-y", "t", "2026-12-10T13:00:00+01:00")
        called = []
        st = {"sent": [], "used_items": {"ru": {"item-y": "x"}}}
        backfill.process(st, TZ, datetime(2026, 12, 10, 13, 5, tzinfo=TZ), lambda *a: called.append(a))
        self.assertEqual(backfill.load()["entries"][0]["status"], "skipped")
        self.assertEqual(called, [])

    def test_no_send_at_night(self):
        backfill.add("ru", "item-z", "t", "2026-12-10T13:00:00+01:00")
        called = []
        backfill.process({"sent": [], "used_items": {}}, TZ, datetime(2026, 12, 11, 2, 0, tzinfo=TZ), lambda *a: called.append(a))
        self.assertEqual(called, [])

    def test_spacing_blocks_send_near_regular_slot(self):
        backfill.add("ru", "item-w", "t", "2026-12-10T11:30:00+01:00")
        called = []
        backfill.process({"sent": [], "used_items": {}}, TZ, datetime(2026, 12, 10, 11, 40, tzinfo=TZ), lambda *a: called.append(a))
        self.assertEqual(called, [])
        self.assertEqual(backfill.load()["entries"][0]["status"], "queued")

    def test_success_marks_sent(self):
        backfill.add("ru", "item-ok", "t", "2026-12-10T13:00:00+01:00")
        def ok(lang, st, item_id):
            return {"item": {"url": "u"}}, {"message_id": 77}
        backfill.process({"sent": [], "used_items": {}}, TZ, datetime(2026, 12, 10, 13, 5, tzinfo=TZ), ok)
        e = backfill.load()["entries"][0]
        self.assertEqual(e["status"], "sent")
        self.assertEqual(e["message_id"], 77)

class ScanTests(unittest.TestCase):
    def setUp(self):
        p = backfill._p()
        if p.exists(): p.unlink()
        qp = quota._p()
        if qp.exists(): qp.unlink()

    def test_baseline_then_new_items_are_queued(self):
        with mock.patch.object(digest, "list_items", return_value=[{"id": "a"}, {"id": "b"}]):
            self.assertEqual(backfill.scan_new_digest_items({"used_items": {}}, TZ, datetime(2026, 12, 9, 23, 0, tzinfo=TZ)), 0)
        with mock.patch.object(digest, "list_items", return_value=[{"id": "new1"}, {"id": "a"}, {"id": "b"}]), \
             mock.patch.object(digest, "load_item", return_value={"title": "New story"}):
            n = backfill.scan_new_digest_items({"used_items": {}}, TZ, datetime(2026, 12, 10, 9, 0, tzinfo=TZ))
        self.assertEqual(n, 2)   # one per channel
        entries = backfill.load()["entries"]
        self.assertEqual({e["lang"] for e in entries}, {"ru", "en"})
        for e in entries:
            t = backfill._dt(e["planned_at"])
            self.assertTrue(backfill.in_daytime(t))

class QuotaSlotTests(unittest.TestCase):
    def test_quota_error_detected(self):
        self.assertTrue(backfill.is_quota_error(RuntimeError("openai chat/completions 429: credit_balance_exhausted")))
        self.assertTrue(backfill.is_quota_error(RuntimeError("openai chat/completions 429: insufficient_quota")))
        self.assertFalse(backfill.is_quota_error(RuntimeError("openai chat/completions 429: rate_limit_exceeded")))
        self.assertFalse(backfill.is_quota_error(RuntimeError("post rejected after retries: headline ends with a period")))

    def test_build_raises_transient_on_quota(self):
        item = {"id": "q1", "url": "u", "title": "t", "sources": [], "summary": "", "why": "", "source_texts": []}
        with mock.patch.object(digest, "pick", return_value=item), \
             mock.patch.object(jobs.writer, "choose_format", return_value="message"), \
             mock.patch.object(jobs.writer, "write", side_effect=RuntimeError("openai chat/completions 429: insufficient_quota")):
            with self.assertRaises(jobs.TransientError):
                jobs.build("ru", {"used_items": {}, "fmt": {}})

if __name__ == "__main__":
    unittest.main()
