"""Reproduce the 6 Dec 11:00 failures (fact-check + over-length) and the slot-drop, without calling APIs."""
import os, tempfile, unittest
from datetime import datetime, timedelta, time as dtime
from pathlib import Path
from unittest import mock

# Isolate volume and skip any live tokens before app imports read env.
_tmp = tempfile.mkdtemp(prefix="autoposter-test-")
os.environ["DATA_DIR"] = _tmp
os.environ["POSTING_ENABLED"] = "false"
os.environ.setdefault("TZ", "Europe/Madrid")

from app import formatter, writer, jobs, main, digest


class LengthTests(unittest.TestCase):
    def _post(self, body_chars, lang="en"):
        body = ("The model billed this as a breakthrough, which, sure. " * 80)
        body = body[:body_chars]
        ending = "Verdict: the spreadsheet is doing cardio."
        return f"**A $250M detector with an unchecked decimal**\n\n{body}\n\n{ending}"

    def test_2322_message_is_under_telegram_limit(self):
        """The 6 Dec EN failure: 2322 > 2300 soft cap used to reject the slot. Telegram allows 4096."""
        markup = self._post(2400)
        h = formatter.to_tg_html(markup)
        vis = formatter.visible_len(h)
        self.assertGreater(vis, 2300)
        self.assertLess(vis, 4096)
        errs = formatter.validate("en", markup, h, "message", used=[], banned=[])
        self.assertFalse(any("too long" in e for e in errs), errs)
        self.assertLessEqual(vis, formatter.hard_limit("message"))

    def test_hard_limits_match_telegram(self):
        self.assertEqual(formatter.hard_limit("message"), 4096)
        self.assertEqual(formatter.hard_limit("photo"), 1024)

    def test_trim_keeps_headline_and_ending_and_valid_html(self):
        markup = self._post(3500)
        h = formatter.to_tg_html(markup)
        self.assertGreater(formatter.visible_len(h), 1024)
        trimmed, h2 = formatter.trim_markup(markup, 1024)
        self.assertLessEqual(formatter.visible_len(h2), 1024)
        self.assertTrue(formatter.tags_balanced(h2))
        self.assertTrue(trimmed.startswith("**A $250M detector"))
        self.assertIn("Verdict:", trimmed)
        # paragraph boundary: no mid-word cut of the headline
        first = trimmed.split("\n")[0]
        self.assertTrue(first.startswith("**") and first.endswith("**"))

    def test_length_feedback_names_the_target(self):
        msg = formatter.length_feedback("message", 2322)
        self.assertIn("2322", msg)
        self.assertIn("1900", msg)
        self.assertIn("4096", msg)

    def test_caption_over_1024_is_still_a_hard_fail_until_trim(self):
        markup = self._post(1200)
        h = formatter.to_tg_html(markup)
        vis = formatter.visible_len(h)
        self.assertGreater(vis, 1024)
        errs = formatter.validate("en", markup, h, "photo", used=[], banned=[])
        self.assertTrue(any("caption too long" in e and "1024" in e for e in errs), errs)
        trimmed, h2 = formatter.trim_markup(markup, 1024)
        self.assertLessEqual(formatter.visible_len(h2), 1024)
        errs2 = formatter.validate("en", trimmed, h2, "photo", used=[], banned=[])
        self.assertFalse(any("too long" in e for e in errs2), errs2)


class FactCheckFeedbackTests(unittest.TestCase):
    def test_feedback_quotes_the_exact_claim_and_mentions_cover(self):
        claim = "Меню ChatGPT продаёт лучше соцсетей."
        msg = writer.unsupported_feedback(claim)
        self.assertIn(claim, msg)
        self.assertIn("Remove or rephrase", msg)
        self.assertIn("cover", msg.lower())

    def test_post_rejected_flags_fact_check(self):
        err = writer.PostRejected([writer.unsupported_feedback("Меню ChatGPT продаёт лучше соцсетей.")], "item-a")
        self.assertTrue(err.is_fact_check())
        self.assertIn("item-a", [err.item_id])
        self.assertFalse(writer.PostRejected(["voice too dry / digest-like: flat"]).is_fact_check())

    def test_build_falls_back_to_next_digest_item(self):
        item_a = {"id": "aaa", "url": "https://example.com/a", "title": "A", "sources": ["https://a.example"], "summary": "", "why": "", "source_texts": []}
        item_b = {"id": "bbb", "url": "https://example.com/b", "title": "B", "sources": ["https://b.example"], "summary": "", "why": "", "source_texts": []}
        calls = {"write": 0, "cover": 0}

        def fake_write(lang, item, fmt, tries=6):
            calls["write"] += 1
            if item["id"] == "aaa":
                raise writer.PostRejected([writer.unsupported_feedback("Меню ChatGPT продаёт лучше соцсетей.")], item["id"])
            return {"cover": {"scene": "a robot", "text": "", "sticker": ""}, "skeleton": "ok", "markup": "**Headline**\n\nBody.\n\nEnding."}, \
                   "**Headline**\n\nBody.\n\nEnding.", "<b>Headline</b>\n\nBody.\n\nEnding."

        def fake_pick(used, avoid=(), skip_ids=()):
            skip = set(skip_ids or [])
            if "aaa" not in skip:
                return item_a
            if "bbb" not in skip:
                return item_b
            return None

        def fake_cover(lang, cover, st, post_id):
            calls["cover"] += 1
            return Path(_tmp) / "cover.png", "prompt"

        st = {"used_items": {}, "fmt": {}, "sent": [], "slots": {}, "palette": {}}
        with mock.patch.object(digest, "pick", side_effect=fake_pick), \
             mock.patch.object(writer, "write", side_effect=fake_write), \
             mock.patch.object(writer, "choose_format", return_value="message"), \
             mock.patch("app.jobs.images.make_cover", side_effect=fake_cover), \
             mock.patch("app.jobs.config.PUBLIC_BASE_URL", "https://example.invalid"):
            payload, meta, spec = jobs.build("ru", st)
        self.assertEqual(meta["item"]["id"], "bbb")
        self.assertEqual(calls["write"], 2)
        self.assertEqual(payload["method"], "sendMessage")


class SlotRetryTests(unittest.TestCase):
    def setUp(self):
        self.tz = main.TZ
        self.slot = datetime(2026, 12, 6, 11, 0, tzinfo=self.tz)

    def test_failed_slot_is_retried_inside_grace(self):
        rec = {"status": "retry", "attempts": 1, "error": "unsupported claim",
               "next_try": "2026-12-06T11:04:00+01:00"}
        now = datetime(2026, 12, 6, 11, 5, tzinfo=self.tz)
        self.assertTrue(main.in_grace(now, self.slot))
        self.assertEqual(main.should_attempt(rec, now, self.slot), "run")

    def test_sent_slot_is_not_retried(self):
        rec = main.parse_slot("sent:42")
        now = datetime(2026, 12, 6, 11, 5, tzinfo=self.tz)
        self.assertEqual(main.should_attempt(rec, now, self.slot), "skip")

    def test_legacy_failed_string_is_exhausted_in_grace_but_eligible_for_catchup(self):
        rec = main.parse_slot("failed")
        now_grace = datetime(2026, 12, 6, 11, 10, tzinfo=self.tz)
        self.assertEqual(main.should_attempt(rec, now_grace, self.slot), "skip")
        now_noon = datetime(2026, 12, 6, 12, 10, tzinfo=self.tz)
        self.assertTrue(main.should_catchup(rec, now_noon, self.slot))

    def test_catchup_stops_at_17_00(self):
        rec = main.parse_slot("failed")
        too_late = datetime(2026, 12, 6, 17, 1, tzinfo=self.tz)
        self.assertFalse(main.should_catchup(rec, too_late, self.slot))

    def test_catchup_not_during_grace_and_not_after_sent(self):
        rec = main.parse_slot("failed")
        in_grace = datetime(2026, 12, 6, 11, 10, tzinfo=self.tz)
        self.assertFalse(main.should_catchup(rec, in_grace, self.slot))
        rec2 = {"status": "sent", "message_id": "9"}
        noon = datetime(2026, 12, 6, 12, 10, tzinfo=self.tz)
        self.assertFalse(main.should_catchup(rec2, noon, self.slot))

    def test_catchup_once_flag(self):
        rec = {"status": "failed", "attempts": 3, "catchup_attempted": True}
        noon = datetime(2026, 12, 6, 12, 10, tzinfo=self.tz)
        self.assertFalse(main.should_catchup(rec, noon, self.slot))

    def test_backoff_wait(self):
        rec = {"status": "retry", "attempts": 1, "next_try": "2026-12-06T11:12:00+01:00"}
        now = datetime(2026, 12, 6, 11, 10, tzinfo=self.tz)
        self.assertEqual(main.should_attempt(rec, now, self.slot), "wait")

    def test_max_attempts_inside_grace_not_run(self):
        rec = {"status": "failed", "attempts": 3, "error": "still bad"}
        now = datetime(2026, 12, 6, 11, 20, tzinfo=self.tz)
        self.assertEqual(main.should_attempt(rec, now, self.slot), "skip")


if __name__ == "__main__":
    unittest.main()
