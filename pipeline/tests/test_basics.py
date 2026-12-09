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
