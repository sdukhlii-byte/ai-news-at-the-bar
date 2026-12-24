"""Quota circuit-breaker, no-retry 429s, stale backfill expiry, and drain caps."""
import io, json, os, tempfile, unittest, urllib.error
from datetime import datetime, timedelta
from unittest import mock
from zoneinfo import ZoneInfo

_tmp = tempfile.mkdtemp(prefix="autoposter-quota-")
os.environ["DATA_DIR"] = _tmp
os.environ["POSTING_ENABLED"] = "false"
os.environ.setdefault("TZ", "Europe/Madrid")

from app import backfill, config, jobs, llm, main, quota, writer

TZ = ZoneInfo("Europe/Madrid")


def _http_error(code, body):
    return urllib.error.HTTPError(
        "https://api.openai.com/v1/chat/completions",
        code,
        "error",
        hdrs=None,
        fp=io.BytesIO(body.encode("utf-8")),
    )


class QuotaClassifyTests(unittest.TestCase):
    def test_billing_429_is_quota_not_rate_limit(self):
        self.assertEqual(quota.classify_http(429, '{"error":{"code":"credit_balance_exhausted"}}'), "quota")
        self.assertEqual(quota.classify_http(429, '{"error":{"type":"insufficient_quota"}}'), "quota")
        self.assertTrue(quota.is_quota_exhausted_error(RuntimeError("openai chat/completions 429: insufficient_quota")))

    def test_rate_limit_429_is_not_quota(self):
        self.assertEqual(quota.classify_http(429, '{"error":{"code":"rate_limit_exceeded"}}'), "rate_limit")
        self.assertFalse(quota.is_quota_exhausted_error(RuntimeError("openai chat/completions 429: rate_limit_exceeded")))
        self.assertTrue(quota.is_rate_limit_error(RuntimeError("openai chat/completions 429: rate_limit_exceeded")))


class QuotaBreakerTests(unittest.TestCase):
    def setUp(self):
        for p in (quota._p(), backfill._p()):
            if p.exists():
                p.unlink()

    def test_backoff_schedule_and_persist(self):
        now = datetime(2026, 12, 10, 12, 0, tzinfo=TZ)
        quota.trip("insufficient_quota", now)
        self.assertTrue(quota.is_blocked(now))
        until1 = quota.blocked_until(now)
        self.assertEqual(until1, now + timedelta(hours=1))
        # Still blocked 30 min later; a second trip does not stack another window.
        later = now + timedelta(minutes=30)
        quota.trip("insufficient_quota", later)
        self.assertEqual(quota.load()["failures"], 1)
        # After the first window, the next failure uses 2h.
        after = until1 + timedelta(seconds=1)
        self.assertFalse(quota.is_blocked(after))
        quota.trip("credit_balance_exhausted", after)
        self.assertEqual(quota.load()["failures"], 2)
        self.assertEqual(quota.blocked_until(after), after + timedelta(hours=2))
        # Reload from disk: restart must not clear the cooldown.
        snap = quota.snapshot(after)
        self.assertTrue(snap["blocked"])
        self.assertEqual(snap["failures"], 2)

    def test_success_resets_backoff(self):
        now = datetime(2026, 12, 10, 12, 0, tzinfo=TZ)
        quota.trip("insufficient_quota", now)
        self.assertTrue(quota.is_blocked(now))
        quota.note_success(now + timedelta(minutes=5))
        self.assertFalse(quota.is_blocked(now + timedelta(minutes=5)))
        self.assertEqual(quota.load()["failures"], 0)

    def test_cli_reset_clears_backoff(self):
        quota.trip("insufficient_quota")
        self.assertTrue(quota.is_blocked())
        quota.reset(reason="cli")
        self.assertFalse(quota.is_blocked())


class LlmRetryTests(unittest.TestCase):
    def setUp(self):
        for p in (quota._p(), backfill._p()):
            if p.exists():
                p.unlink()

    def test_quota_429_is_not_retried(self):
        calls = {"n": 0}

        def boom(*a, **k):
            calls["n"] += 1
            raise _http_error(429, '{"error":{"code":"credit_balance_exhausted","type":"insufficient_quota"}}')

        with mock.patch("urllib.request.urlopen", side_effect=boom), mock.patch("time.sleep") as slept:
            with self.assertRaises(RuntimeError) as ctx:
                llm._post("chat/completions", {"model": "x"}, retries=2)
        self.assertIn("credit_balance_exhausted", str(ctx.exception))
        self.assertEqual(calls["n"], 1)
        slept.assert_not_called()
        self.assertTrue(quota.is_blocked())

    def test_blocked_breaker_skips_http(self):
        quota.trip("insufficient_quota")
        with mock.patch("urllib.request.urlopen") as urlopen:
            with self.assertRaises(quota.QuotaBlocked):
                llm._post("images/generations", {"model": "img"}, retries=2)
        urlopen.assert_not_called()

    def test_rate_limit_429_still_retries(self):
        calls = {"n": 0}

        def boom(*a, **k):
            calls["n"] += 1
            raise _http_error(429, '{"error":{"code":"rate_limit_exceeded"}}')

        with mock.patch("urllib.request.urlopen", side_effect=boom), mock.patch("time.sleep"):
            with self.assertRaises(RuntimeError):
                llm._post("chat/completions", {"model": "x"}, retries=2)
        self.assertEqual(calls["n"], 3)
        self.assertFalse(quota.is_blocked())

    def test_success_after_trip_resets_when_cooldown_over(self):
        quota.trip("insufficient_quota")
        # Cooldown still active: call is refused without HTTP.
        with mock.patch("urllib.request.urlopen") as urlopen:
            with self.assertRaises(quota.QuotaBlocked):
                llm.chat_json("m", "s", "u")
        urlopen.assert_not_called()
        quota.reset(reason="test")
        payload = {"choices": [{"message": {"content": json.dumps({"ok": True})}}]}
        # urlopen is used as json.load(urlopen(...)), so return a file-like JSON body.
        body = io.BytesIO(json.dumps(payload).encode())
        with mock.patch("urllib.request.urlopen", return_value=body):
            out = llm.chat_json("m", "s", "u")
        self.assertEqual(out, {"ok": True})
        self.assertFalse(quota.is_blocked())
        self.assertEqual(quota.load()["failures"], 0)


class BackfillDrainTests(unittest.TestCase):
    def setUp(self):
        for p in (quota._p(), backfill._p()):
            if p.exists():
                p.unlink()

    def test_global_backoff_stops_other_due_entries_on_next_tick(self):
        backfill.add("en", "item-a", "a", "2026-12-10T14:00:00+01:00")
        backfill.add("ru", "item-b", "b", "2026-12-10T14:00:00+01:00")
        calls = []

        def boom(lang, st, item_id):
            calls.append((lang, item_id))
            raise RuntimeError('openai chat/completions 429: {"code": "credit_balance_exhausted"}')

        now = datetime(2026, 12, 10, 14, 5, tzinfo=TZ)
        st = {"sent": [], "used_items": {}}
        backfill.process(st, TZ, now, boom)
        self.assertEqual(len(calls), 1)
        # Next scheduler tick ~20s later must not pick the other due entry.
        backfill.process(st, TZ, now + timedelta(seconds=20), boom)
        self.assertEqual(len(calls), 1)
        statuses = {e["item_id"]: e["status"] for e in backfill.load()["entries"]}
        self.assertEqual(statuses["item-a"], "queued")
        self.assertEqual(statuses["item-b"], "queued")
        self.assertEqual(backfill.load()["entries"][0]["attempts"], 0)

    def test_stale_queued_items_are_expired(self):
        backfill.save({"entries": [{
            "lang": "ru", "item_id": "old-news", "title": "old",
            "planned_at": "2026-12-07T13:00:00+01:00",
            "queued_at": "2026-12-07T12:00:00+01:00",
            "status": "queued", "attempts": 0, "note": "missed",
        }]})
        called = []
        now = datetime(2026, 12, 10, 14, 0, tzinfo=TZ)  # >72h later
        n = backfill.expire_stale(now, TZ)
        self.assertEqual(n, 1)
        self.assertEqual(backfill.load()["entries"][0]["status"], "expired")
        backfill.process({"sent": [], "used_items": {}}, TZ, now, lambda *a: called.append(a))
        self.assertEqual(called, [])

    def test_fresh_item_is_not_expired(self):
        backfill.save({"entries": [{
            "lang": "en", "item_id": "fresh", "title": "fresh",
            "planned_at": "2026-12-10T13:00:00+01:00",
            "queued_at": "2026-12-10T12:00:00+01:00",
            "status": "queued", "attempts": 0,
        }]})
        now = datetime(2026, 12, 10, 14, 0, tzinfo=TZ)
        self.assertEqual(backfill.expire_stale(now, TZ), 0)
        self.assertEqual(backfill.load()["entries"][0]["status"], "queued")

    def test_daily_cap_blocks_further_backfill(self):
        today = "2026-12-10T12:30:00+01:00"
        backfill.save({"entries": [
            {"lang": "ru", "item_id": "done-1", "title": "a", "planned_at": today,
             "status": "sent", "sent_at": today, "message_id": 1, "attempts": 0},
            {"lang": "ru", "item_id": "done-2", "title": "b", "planned_at": today,
             "status": "sent", "sent_at": today, "message_id": 2, "attempts": 0},
            {"lang": "ru", "item_id": "pending", "title": "c",
             "planned_at": "2026-12-10T14:00:00+01:00",
             "queued_at": "2026-12-10T13:00:00+01:00",
             "status": "queued", "attempts": 0},
        ]})
        called = []
        now = datetime(2026, 12, 10, 14, 5, tzinfo=TZ)
        self.assertGreaterEqual(config.BACKFILL_MAX_PER_DAY, 1)
        with mock.patch.object(config, "BACKFILL_MAX_PER_DAY", 2):
            backfill.process({"sent": [], "used_items": {}}, TZ, now, lambda *a: called.append(a) or ({"item": {"url": "u"}}, {"message_id": 9}))
        self.assertEqual(called, [])
        pending = [e for e in backfill.load()["entries"] if e["item_id"] == "pending"][0]
        self.assertEqual(pending["status"], "queued")

    def test_clear_queued_keeps_history(self):
        backfill.save({"entries": [
            {"lang": "ru", "item_id": "q", "planned_at": "2026-12-10T14:00:00+01:00", "status": "queued"},
            {"lang": "en", "item_id": "s", "planned_at": "2026-12-10T14:00:00+01:00", "status": "sent"},
        ]})
        self.assertEqual(backfill.clear_queued(), 1)
        left = backfill.load()["entries"]
        self.assertEqual(len(left), 1)
        self.assertEqual(left[0]["status"], "sent")
        self.assertEqual(backfill.counts()["queued"], 0)
        self.assertEqual(backfill.counts()["sent"], 1)


class WriterAndSlotTests(unittest.TestCase):
    def setUp(self):
        for p in (quota._p(), backfill._p()):
            if p.exists():
                p.unlink()

    def test_writer_does_not_retry_quota_errors(self):
        item = {"id": "q1", "title": "t", "summary": "", "why": "", "sources": [], "source_texts": []}
        with mock.patch.object(writer.state, "phrases", return_value={"used": []}), \
             mock.patch.object(writer.llm, "chat_json", side_effect=RuntimeError("openai chat/completions 429: insufficient_quota")) as chat:
            with self.assertRaises(RuntimeError):
                writer.write("en", item, "message", tries=6)
        self.assertEqual(chat.call_count, 1)

    def test_build_does_not_try_other_items_on_quota(self):
        item = {"id": "q1", "url": "u", "title": "t", "sources": [], "summary": "", "why": "", "source_texts": []}
        with mock.patch.object(jobs.digest, "pick", return_value=item) as pick, \
             mock.patch.object(jobs.writer, "choose_format", return_value="message"), \
             mock.patch.object(jobs.writer, "write", side_effect=RuntimeError("openai chat/completions 429: insufficient_quota")):
            with self.assertRaises(jobs.TransientError):
                jobs.build("ru", {"used_items": {}, "fmt": {}})
        self.assertEqual(pick.call_count, 1)

    def test_tick_skips_due_slots_during_quota_backoff(self):
        quota.trip("credit_balance_exhausted")
        slot = datetime(2026, 12, 10, 11, 0, tzinfo=TZ)
        key = "2026-12-10 11:00 ru"
        with mock.patch.object(config, "POSTING_ENABLED", True), \
             mock.patch.object(main, "due", return_value=[("ru", key, slot)]), \
             mock.patch.object(main, "catchup_failed_slots"), \
             mock.patch.object(main.jobs, "publish") as publish, \
             mock.patch.object(main.backfill, "scan_new_digest_items"), \
             mock.patch.object(main.backfill, "register_owed_slots"), \
             mock.patch.object(main.backfill, "reconcile_owed"), \
             mock.patch.object(main.backfill, "process") as process, \
             mock.patch.object(main.state, "load", return_value={"slots": {}, "used_items": {}, "sent": []}):
            main.tick()
        publish.assert_not_called()
        process.assert_called()

    def test_health_includes_quota_and_queue_counts(self):
        quota.trip("insufficient_quota")
        backfill.save({"entries": [
            {"lang": "ru", "item_id": "q", "planned_at": "2026-12-10T14:00:00+01:00", "status": "queued", "title": "t"},
        ]})
        snap = quota.snapshot()
        counts = backfill.counts()
        self.assertTrue(snap["blocked"])
        self.assertEqual(counts["queued"], 1)
        # /health payload fields are assembled from the same helpers.
        self.assertIn("backoff_hours", snap)


if __name__ == "__main__":
    unittest.main()
