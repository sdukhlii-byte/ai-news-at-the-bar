import os, json, tempfile, unittest
from pathlib import Path
from datetime import date
os.environ["DATA_DIR"] = tempfile.mkdtemp()
os.environ["PUBLISHING_ENABLED"] = "false"
from app import config, db, llm, publish, render

class T(unittest.TestCase):
    def test_norm_url(self):
        self.assertEqual(db.norm_url("https://www.Example.com/a/?utm_source=x#f"), db.norm_url("http://example.com/a"))
        self.assertEqual(db.norm_url("https://twitter.com/a/status/1"), db.norm_url("https://x.com/a/status/1"))

    def test_seed(self):
        db.seed_if_empty()
        c = db.counts()
        self.assertGreater(c.get("digest", 0), 20); self.assertGreater(c.get("hot", 0), 30)
        self.assertEqual(db.kv_get("next_issue"), 5)

    def test_publish_guard(self):
        with self.assertRaises(publish.Disabled): publish.ingest([{"title": "x"}])
        with self.assertRaises(publish.Disabled): publish.tg_send("x")
        with self.assertRaises(publish.Disabled): publish.sheet_rows([["a"]])

    def _digest(self, telegram, ingest):
        from unittest import mock
        from app import pipeline
        cand = {"id": "c0", "source": "OpenAI", "title": "T", "url": "https://a.com/tg", "date": "", "text": "x"}
        item = {"type": "Статья/релиз", "title": "Тест", "summary": "Раз два.", "why": "w", "how": "h", "read_time": "1",
                "input_ids": ["c0"], "sources": [{"label": "A", "url": "https://a.com/tg"}]}
        run = mock.Mock(spent=0.0)
        run.chat_json.side_effect = [{"picks": [{"ids": ["c0"]}]}, {"items": [item], "lead": 1, "try_today": "1) x"}, {"ok": True}]
        with mock.patch.object(config, "PUBLISHING_ENABLED", True), mock.patch.object(config, "TELEGRAM_ENABLED", telegram), \
             mock.patch.object(config, "TELEGRAM_BOT_TOKEN", "t"), mock.patch.object(config, "STAN_CHAT_ID", "1"), \
             mock.patch.object(pipeline.llm, "Run", return_value=run), mock.patch.object(pipeline.sources, "collect", return_value=[cand]), \
             mock.patch.object(pipeline, "_texts", side_effect=lambda c, per=0: c), \
             mock.patch.object(publish, "ingest", ingest), \
             mock.patch.object(publish, "_req", return_value=(200, {"ok": True, "result": {"message_id": 1}})) as req:
            try: return pipeline.run_digest(dry=False), req.call_count
            finally: publish.notify("alert"); self.calls = req.call_count

    def test_telegram_switch(self):
        from unittest import mock
        blog = mock.Mock()
        res, n = self._digest(False, blog)
        self.assertEqual(res["status"], "done"); blog.assert_called_once(); self.assertEqual(self.calls, 0)
        res, n = self._digest(True, mock.Mock())
        self.assertGreaterEqual(n, 2)
        before = db.kv_get("next_issue")
        with self.assertRaises(RuntimeError): self._digest(False, mock.Mock(side_effect=RuntimeError("ingest 500")))
        self.assertEqual(db.kv_get("next_issue"), before); self.assertEqual(self.calls, 0)

    def test_budget(self):
        r = llm.Run("t", 0.10)
        r.spent = 0.09
        with self.assertRaises(llm.BudgetError): r.check(0.05)
        db.add_spend("t", "gpt-5.5", 0, 0, 0, config.MONTHLY_BUDGET_USD)
        with self.assertRaises(llm.BudgetError): llm.Run("t2", 5).check(0.0)

    def test_cost(self):
        _, _, _, usd = llm.cost("gpt-5.5", {"prompt_tokens": 1_000_000, "completion_tokens": 100_000})
        self.assertAlmostEqual(usd, 5.0 + 3.0)

    def test_render_roundtrip(self):
        items = [{"type": "Деньги/кейс", "title": "Тест $1M", "sources": [{"label": "A", "url": "https://a.com/x"}],
                  "summary": "Раз. Два три четыре пять шесть семь восемь девять десять одиннадцать двенадцать тринадцать.", "why": "w", "how": "1) a 2) b", "read_time": "5 минут"}]
        md = render.digest_md(date(2026, 12, 10), 5, items, "1) x 2) y")
        self.assertIn("выпуск №5", md); self.assertIn("**1. Деньги/кейс: Тест $1M**", md)
        posts = render.digest_posts(date(2026, 12, 10), items, "1) x", 1, "2026-12-10T09:00:00+01:00")
        self.assertEqual(posts[0]["is_lead"], True); self.assertEqual(posts[-1]["position"], 99)
        self.assertTrue(all(len(p) < 4096 for p in publish.chunks(md * 30)))

if __name__ == "__main__":
    unittest.main()
