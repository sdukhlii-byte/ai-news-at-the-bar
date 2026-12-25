# AI Поток pipeline (Railway)

Replaces Добби's two Grok Bot routines for the personal blog https://aipotok.lovable.app:

| Job | Madrid time | Output |
|---|---|---|
| Экспертный AI-дайджест | 09:00 daily | blog (ingest), Google Sheet «Дайджест», Telegram DM to Stan via @postragentapp |
| Горячие новости | 12:00, 15:00, 18:00, 21:00 | blog «Горячее» stream only, silent (alert after 2 failed publishes in a row) |

Personal project. Runs on the personal Railway account sdukhlii-byte, project ai-news-at-the-bar, next to the autoposter (which reads the blog's public pages, so whatever is published here also feeds the two Telegram channels). Never on GG.

## Pipeline per run
1. **Sources (no X):** RSS/Atom of labs and authors (OpenAI, Google AI, DeepMind, Hugging Face, Simon Willison, Latent Space, Interconnects, Ben's Bites, Raschka, MIT TR, TechCrunch AI, YC, Addy Osmani blog), Hacker News via Algolia API, Product Hunt Atom feed, arXiv cs.AI/cs.CL (keyword-filtered, digest only).
2. **Dedup** in code against SQLite (seeded from Добби's sent.json + hot-sent.json + issue №4 of 2026-12-07).
3. **Select** with FAST_MODEL (gpt-5.4-mini).
4. **Fetch** primary-source texts (+ HN discussion).
5. **Write:** digest with WRITE_MODEL (gpt-5.5), hot with FAST_MODEL. Only URLs that were in the input are kept as sources.
6. **Fact-check** each item against its own source texts (FAST_MODEL), one fix pass, then drop.
7. **Publish** (only with PUBLISHING_ENABLED=true): ingest, sheet rows, Telegram DM (short message + full issue as replies).

## Switches
- PUBLISHING_ENABLED=false (default): scheduled slots are logged as disabled; nothing is generated or sent. Every publish function also refuses on its own.
- TELEGRAM_ENABLED=false: no Telegram messages at all (digest DM and alerts); blog and sheet keep working. Default true.
- SCHEDULED_DRY_RUN=true (only with publishing off): scheduled slots run the full pipeline into /data/dryrun.
- Sheets: off while GOOGLE_SA_JSON is empty.

## Spending caps
- Per run: RUN_BUDGET_DIGEST_USD (1.50), RUN_BUDGET_HOT_USD (0.30); a call is refused if its expected cost doesn't fit.
- Per month: MONTHLY_BUDGET_USD (30), counted on the volume from real token usage x OpenAI prices in app/config.py; above it no LLM calls and one Telegram alert per month.
- OpenAI 429 quota/credit errors are temporary: the slot is retried every RETRY_GAP_MIN within its grace window, not counted as a failed attempt; one alert per day.

## Volume
/data: pipeline.db (items, topics, slots, spend, kv incl. next_issue), backups/ (daily, 14 kept), dryrun/.

## CLI
- python -m app.cli dry-run digest|hot [--since-hours N]
- python -m app.cli status | ping
- python -m app.cli import-sent sent.json hot-sent.json (merge Добби's latest files at cutover)
- python -m unittest discover -s tests -v
