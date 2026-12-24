# AI News at the Bar: autoposter

Two Telegram channels, one service:

| | RU | EN |
|---|---|---|
| Channel | «Новости ИИ и нейросетей \| ChatGPT» @ii_novosti_u_stoiki | «AI News \| ChatGPT & Neural Networks» @ai_news_at_the_bar |
| chat_id | -1005995692472 | -1005872772765 |
| Bot | @postragentapp (admin in both) | same |

Personal project. Runs on the personal Railway account (sdukhlii-byte), never on the GG or Coinplay accounts.

## What it does, per slot
1. **News**: newest unused item from the AI Поток digest (`DIGEST_SITE`, public site; item page gives title, summary, sources). Fetches the primary source page too, so facts are grounded in it. Skips casino/betting topics. Each channel tracks its own used items and prefers news the sibling channel hasn't used.
2. **Write** (`TEXT_MODEL`): style guide sections (RU: 1-8, 10, 11; EN: 12) + last 15 journal entries + banned phrases. Format is chosen per post: long (1100-1900 chars, `sendMessage` + `link_preview_options` with `show_above_text`, cover served from the service's own `/covers/`) or short (≤950 chars, `sendPhoto` + caption). Ratio `SHORT_POST_RATIO`.
3. **Check** (no LLM): visible length, balanced tags, bold first line, ≤3 subheadings (≤2 EN), ≤3 quotes, no hashtags/CTA, banned phrases, anti-repeat vs journal (similar subheading / ending / headline = rejected). **Fact check** (`CHECK_MODEL`): every number, name, date and quote (including cover text) must be in the source, else rewrite with the exact claim as feedback. After retries, try the next digest item rather than leaving the slot empty. Over-length drafts are asked to shorten, then trimmed at a paragraph boundary down to Telegram's real limit (4096 / 1024), never rejected for a soft target.
4. **Cover** (`gpt-image-2`, 1024x1024): palette rotates, generic fictional characters only; a vision pass verifies the headline text came out verbatim (up to 3 tries).
5. **Send**, then write used-phrases journal + used item to the volume.

## Schedule (Europe/Madrid)
`POST_TIMES_RU`, `POST_TIMES_EN` = `11:00,19:00` (Stan's choice: 2 per day per channel). To use "N per day" instead, clear `POST_TIMES_<LANG>` and set `POSTS_PER_DAY_<LANG>`; slots are spread evenly between `WINDOW_START` and `WINDOW_END`. A slot fires inside `MISSED_GRACE_MIN` (30) minutes after its time. If generation fails, the slot is retried a few times inside that window (it is not consumed as a permanent failure). A same-day morning slot that still failed is caught up once before 17:00 local; after 17:00 it is left alone so 19:00 can run. Slots are marked `started` before sending, so a crash/redeploy can't double-post a successful send.

## THE switch
`POSTING_ENABLED=false` (default): scheduler runs and logs `[slot] ... due, POSTING_ENABLED=false -> nothing generated, nothing sent`; no OpenAI spend, no Telegram calls.
`POSTING_ENABLED=true`: goes live at the next slot.

## Volume
Mount at `/data`: `state.json`, `used-phrases-ru.json`, `used-phrases-en.json` (seeded from `seed/`), `covers/`, `backfill.json`, `openai_quota.json`.

## Env
See `.env.example`. Secrets: `TELEGRAM_BOT_TOKEN`, `OPENAI_API_KEY` (Railway service variables only).

## CLI (Railway shell or local)
- `python -m app.cli schedule`
- `python -m app.cli dry-run ru|en`: full generation into `/data/dryrun/<id>/`, sends nothing, records nothing
- `python -m app.cli send-seed ru|en`: sends the approved test posts from `seed_posts/` (refuses unless `POSTING_ENABLED=true`), then journals them
- `python -m app.cli publish-now ru|en`: generate and send one post now (same switch); does not consume a clock slot
- `python -m app.cli backfill-list` / `backfill-clear`: inspect or drop queued backfill entries
- `python -m app.cli quota-status` / `quota-reset`: inspect or clear the OpenAI quota cooldown
- `python -m unittest discover -s tests -v`: unit tests for length trim, fact-check feedback, item fallback, slot retry, quota backoff, and backfill caps

## Personal hosting options (not GG / Coinplay)
1. **Railway, personal account sdukhlii-byte** (chosen): Dockerfile + volume + variables, ~$1-3/month for an idle Python loop plus image/LLM spend.
2. Fly.io personal account: also Dockerfile + volume, free-ish tier for one small machine.
3. Small VPS (Hetzner/Contabo, ~€4/month) with `docker run` + systemd: most control, you maintain it.
4. Home server / Raspberry Pi with Docker: free, but depends on home uptime and internet.
5. Render background worker (paid plan for a persistent disk).
Only Railway/Fly/VPS give a stable public URL for covers; the link-preview format needs one.

## Costs per post (estimate)
Image medium ≈ $0.05, text + checks a few cents. 4 posts/day ≈ $0.3-0.5/day.

## Backfill queue (missed slots)
`backfill.json` on the volume. Seed entries: `seed/backfill.json` (merged once at startup).
- Extra posts only 10:00-22:00 Madrid, at least 90 min from any other post in the same channel and from the regular 11:00/19:00 slots.
- A regular slot that ends its grace window without a post is registered as an owed backfill entry (item = next unused digest item at send time). If that slot is sent later, the owed entry is dropped.
- OpenAI insufficient-quota / credit-balance-exhausted 429s trip a **global** cooldown (default 1h → 2h → 4h → 6h, persisted in `openai_quota.json`). Immediate retries are skipped. The cooldown covers regular 11:00 / 19:00 slots, backfill, text, and image calls. Transient rate-limit 429s still retry with a short delay and do not use this breaker. A successful OpenAI call, or `quota-reset`, clears the cooldown.
- Quota errors do not burn slot, backfill, or writer attempts.
- Queued backfill items older than `BACKFILL_MAX_AGE_HOURS` (default 72) are marked `expired` instead of publishing stale news.
- At most `BACKFILL_MAX_PER_DAY` (default 2) backfill posts per channel per day, still spaced by 90 minutes.
- Writer drafts are capped by `WRITER_TRIES` (default 3). Cover generations are capped by `COVER_TRIES` (default 3).
- New digest items that appear after the baseline snapshot (for example catch-up issue No.4) are auto-queued for both channels at the next free daytime time.
- `/health` shows `slots`, `backfill`, `backfill_counts`, and `quota`.
- CLI: `python -m app.cli backfill-list`, `python -m app.cli backfill-add <ru|en> <item_id|-> <ISO time> [note]`, `python -m app.cli backfill-clear`, `python -m app.cli quota-status`, `python -m app.cli quota-reset`.
