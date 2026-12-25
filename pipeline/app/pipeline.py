"""The two jobs: morning digest and hot news. dry=True writes everything to /data/dryrun and publishes nothing."""
import html as _html, json, threading, zoneinfo
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from . import config, db, llm, prompts, publish, render, sources

TZ = zoneinfo.ZoneInfo(config.TZ)
_SS = config.ROOT / "seed" / "style_sample.md"
STYLE_SAMPLE = _SS.read_text(encoding="utf-8") if _SS.exists() else ""

def _compact(c):
    d = {k: c[k] for k in ("id", "source", "title", "url", "date") if c.get(k)}
    if c.get("snippet"): d["snippet"] = c["snippet"][:250]
    if c.get("points") is not None: d["hn"] = f"{c['points']} points, {c['comments']} comments"
    return d

def _texts(cands, per=5000):
    """Fetch primary-source texts (and HN discussion) for the picked candidates, in parallel."""
    def one(c):
        t = "" if "producthunt.com" in c["url"] else sources.page_text(c["url"], per)
        if not t and c.get("snippet"): t = c["snippet"]
        if c.get("hn_url"): t = (t + "\n" + sources.hn_discussion(c["hn_url"])).strip()
        c["text"] = t or c["title"]
        return c
    with ThreadPoolExecutor(8) as ex:
        return list(ex.map(one, cands))

def _material(c):
    d = _compact(c); d.pop("snippet", None)
    if c.get("hn_url"): d["hn_url"] = c["hn_url"]
    d["text"] = c["text"]
    return d

def _allowed_urls(cands):
    s = set()
    for c in cands:
        s.add(db.norm_url(c["url"]))
        if c.get("hn_url"): s.add(db.norm_url(c["hn_url"]))
    return s

def _clean_sources(item, allowed):
    srcs = []
    for s in item.get("sources") or []:
        if isinstance(s, dict) and s.get("url") and db.norm_url(s["url"]) in allowed:
            srcs.append({"label": s.get("label") or s["url"], "url": s["url"]})
    item["sources"] = srcs
    return item

def _check(run, item, by_id, fix_model):
    """Fact-check against the item's own source texts; one fix pass; returns (item or None, report)."""
    ids = [i for i in item.get("input_ids") or [] if i in by_id]
    if not ids:   # model forgot input_ids: use the candidates whose URL it cites
        urls = {db.norm_url(s["url"]) for s in item.get("sources", [])}
        ids = [k for k, c in by_id.items() if "text" in c and (db.norm_url(c["url"]) in urls or (c.get("hn_url") and db.norm_url(c["hn_url"]) in urls))]
    texts = "\n\n".join(f"[{by_id[i]['url']}]\n{by_id[i].get('text', '')}" for i in ids)[:16000]
    if not texts.strip():
        return None, "dropped: no source text"
    pub = {k: item.get(k) for k in ("title", "summary", "excerpt", "why", "why_important") if item.get(k)}
    r = run.chat_json(config.FAST_MODEL, prompts.FACTCHECK, json.dumps({"item": pub, "sources": texts}, ensure_ascii=False),
                      reasoning=config.FAST_REASONING, max_out=4000)
    if r.get("ok") or not r.get("problems"):
        return item, "ok"
    fixed = run.chat_json(fix_model, prompts.FIX, json.dumps({"item": item, "problems": r["problems"], "sources": texts}, ensure_ascii=False),
                          reasoning=config.FAST_REASONING, max_out=6000)
    for k in ("input_ids", "type", "sources", "read_time"):
        if item.get(k) and not fixed.get(k): fixed[k] = item[k]
    pub2 = {k: fixed.get(k) for k in ("title", "summary", "excerpt", "why", "why_important") if fixed.get(k)}
    r2 = run.chat_json(config.FAST_MODEL, prompts.FACTCHECK, json.dumps({"item": pub2, "sources": texts}, ensure_ascii=False),
                       reasoning=config.FAST_REASONING, max_out=4000)
    claims = [p.get("claim") for p in r["problems"]]
    if r2.get("ok") or not r2.get("problems"):
        return fixed, f"fixed: {claims}"
    return None, f"dropped: {[p.get('claim') for p in r2['problems']]}"

def _out_dir(kind, now):
    d = config.DATA_DIR / "dryrun" / f"{kind}-{now.strftime('%Y-%m-%d-%H%M')}"
    d.mkdir(parents=True, exist_ok=True)
    return d

# ------------------------------------------------------------------ digest
def run_digest(dry, now=None, since=None):
    now = now or datetime.now(TZ)
    run = llm.Run("digest", config.RUN_BUDGET_DIGEST_USD)
    run.check()
    if since is None:
        since = now - timedelta(hours=72 if now.weekday() == 0 else 36)
        last = db.kv_get("last_digest_at")
        if last:
            since = max(min(since, datetime.fromisoformat(last)), now - timedelta(hours=72))
    cands = sources.collect(since)
    print(f"[digest] {len(cands)} candidates since {since.isoformat(timespec='minutes')}")
    issue_no = db.kv_get("next_issue", config.FIRST_ISSUE_NO)
    day = now.date()
    report = {"since": since.isoformat(), "candidates": len(cands), "issue_no": issue_no}
    by_id = {c["id"]: c for c in cands}
    items, extra = [], {}
    if cands:
        sel = run.chat_json(config.FAST_MODEL, prompts.SELECT_DIGEST, json.dumps(
            {"already_covered": db.recent_titles(), "candidates": [_compact(c) for c in cands]}, ensure_ascii=False),
            reasoning=config.FAST_REASONING, max_out=6000)
        picks = [p for p in sel.get("picks", []) if any(i in by_id for i in p.get("ids", []))][:12]
        report["picks"] = picks
        picked = _texts([by_id[i] for p in picks for i in p["ids"] if i in by_id])
        mats = [{"type_hint": p.get("type"), "why_picked": p.get("why"),
                 "inputs": [_material(by_id[i]) for i in p["ids"] if i in by_id]} for p in picks]
        w = run.chat_json(config.WRITE_MODEL, prompts.WRITE_DIGEST, json.dumps(
            {"today": f"{render.WD[day.weekday()]}, {day.isoformat()}", "monday": now.weekday() == 0,
             "style_sample": STYLE_SAMPLE, "materials": mats}, ensure_ascii=False),
            reasoning=config.WRITE_REASONING, max_out=config.MAX_OUTPUT_TOKENS)
        allowed = _allowed_urls(picked)
        drafts = [it for it in (_clean_sources(x, allowed) for x in w.get("items", []) if x.get("title")) if it["sources"]]
        with ThreadPoolExecutor(4) as ex:
            res = list(ex.map(lambda it: _check(run, it, by_id, config.FAST_MODEL), drafts))
        report["factcheck"] = [rep for _, rep in res]
        items = [it for it, _ in res if it and it.get("sources")]
        try: lead_no = int(w.get("lead") or 1)
        except (TypeError, ValueError): lead_no = 1
        lead_title = drafts[lead_no - 1]["title"] if 0 < lead_no <= len(drafts) else None
        lead = next((n for n, (it, _) in enumerate([(x, 0) for x in items], 1) if lead_title and it["title"] == lead_title), 1)
        extra = {"try_today": w.get("try_today", ""), "trends_week": w.get("trends_week", "") if now.weekday() == 0 else "",
                 "lead": lead, "top_summary": w.get("top_summary", "")}
    report["items"] = len(items)
    report["spend_usd"] = round(run.spent, 4)
    md = render.digest_md(day, issue_no, items, extra.get("try_today"), extra.get("trends_week")) if items else ""
    published_at = datetime(day.year, day.month, day.day, 9, 0, tzinfo=TZ).isoformat()
    posts = render.digest_posts(day, items, extra.get("try_today"), extra.get("lead"), published_at) if items else []

    if dry:
        d = _out_dir("digest", now)
        (d / f"{day.isoformat()}.md").write_text(md or "(тихий день: нечего публиковать)\n", encoding="utf-8")
        (d / "posts.json").write_text(json.dumps({"posts": posts}, ensure_ascii=False, indent=1), encoding="utf-8")
        (d / "sheet_rows.json").write_text(json.dumps(render.sheet_rows(day, items, extra.get("try_today")), ensure_ascii=False, indent=1), encoding="utf-8")
        (d / "telegram_preview.html").write_text(_digest_msg(issue_no, extra.get("top_summary", ""), True, items), encoding="utf-8")
        (d / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"[digest] DRY RUN saved to {d}: {len(items)} items, spend {run.spent:.3f} USD")
        return {"status": "dry", "dir": str(d), **report}

    if not items:
        publish.notify("🧠 AI-дайджест: сегодня тихо, свежих материалов с сутью не нашлось.")
        db.kv_set("last_digest_at", now.isoformat())
        return {"status": "quiet", **report}
    site_ok, sheet_note = True, ""
    try:
        publish.ingest(posts)
    except Exception as e:
        if not config.TELEGRAM_ENABLED: raise   # the blog is the only output: retry the slot instead of losing the issue
        site_ok = False; report["ingest_error"] = config.redact(e)[:200]
    if publish.sheets_enabled():
        try: publish.sheet_rows(render.sheet_rows(day, items, extra.get("try_today")))
        except Exception as e: sheet_note = "ошибка записи"; report["sheet_error"] = config.redact(e)[:200]
    else:
        sheet_note = "пока не подключена"
    for it in items:
        db.mark_seen([s["url"] for s in it["sources"]], it["title"], "digest", day.isoformat())
    db.kv_set("next_issue", issue_no + 1)
    db.kv_set("last_digest_at", now.isoformat())
    if config.TELEGRAM_ENABLED:
        first = publish.tg_send(_digest_msg(issue_no, extra.get("top_summary", ""), site_ok, items, sheet_note))
        for part in publish.chunks(md):
            publish.tg_send(publish.md_to_tg_html(part), reply_to=first)
    else:
        print("[digest] TELEGRAM_ENABLED=false -> published without Telegram")
    return {"status": "done", **report}

def _digest_msg(issue_no, top, site_ok, items, sheet_note=""):
    lines = [f"🧠 <b>AI-дайджест №{issue_no}</b>, материалов: {len(items)}", _html.escape(top or "", quote=False), "",
             f'<a href="{config.BLOG_URL}">Блог AI Поток</a>' + ("" if site_ok else " (публикация на сайт не удалась)"),
             f'<a href="{config.SHEET_URL}">Таблица</a>' + (f" ({sheet_note})" if sheet_note else ""),
             "Полный выпуск ниже ⤵"]
    return "\n".join(lines)

# ------------------------------------------------------------------ hot
def run_hot(dry, now=None, since=None):
    now = now or datetime.now(TZ)
    run = llm.Run("hot", config.RUN_BUDGET_HOT_USD)
    run.check()
    if since is None:
        last = db.kv_get("last_hot_at")
        since = datetime.fromisoformat(last) if last else now - timedelta(hours=6)
        since = max(min(since, now - timedelta(hours=3)), now - timedelta(hours=14))
    cands = sources.collect(since, include_arxiv=False)
    print(f"[hot] {len(cands)} candidates since {since.isoformat(timespec='minutes')}")
    report = {"since": since.isoformat(), "candidates": len(cands)}
    by_id = {c["id"]: c for c in cands}
    items = []
    if cands:
        sel = run.chat_json(config.FAST_MODEL, prompts.SELECT_HOT, json.dumps(
            {"already_covered": db.recent_titles(days=4), "candidates": [_compact(c) for c in cands]}, ensure_ascii=False),
            reasoning=config.FAST_REASONING, max_out=4000)
        picks = [p for p in sel.get("picks", []) if any(i in by_id for i in p.get("ids", []))][:6]
        report["picks"] = picks
        if picks:
            picked = _texts([by_id[i] for p in picks for i in p["ids"] if i in by_id], per=4000)
            mats = [{"why_picked": p.get("why"), "inputs": [_material(by_id[i]) for i in p["ids"] if i in by_id]} for p in picks]
            w = run.chat_json(config.FAST_MODEL, prompts.WRITE_HOT, json.dumps({"materials": mats}, ensure_ascii=False),
                              reasoning=config.FAST_REASONING, max_out=8000)
            allowed = _allowed_urls(picked)
            drafts = [it for it in (_clean_sources(x, allowed) for x in w.get("items", []) if x.get("title")) if it["sources"]][:5]
            res = [_check(run, it, by_id, config.FAST_MODEL) for it in drafts]
            report["factcheck"] = [rep for _, rep in res]
            items = [it for it, _ in res if it and it.get("sources")]
    posts = [{"type": "Горячее", "kind": "hot", "title": render.cap(it["title"].strip()), "excerpt": (it.get("excerpt") or "").strip(),
              "why_important": (it.get("why_important") or "").strip(), "sources": it["sources"],
              "published_at": now.isoformat(timespec="seconds")} for it in items]
    report["items"] = len(posts); report["spend_usd"] = round(run.spent, 4)
    if dry:
        d = _out_dir("hot", now)
        (d / "posts.json").write_text(json.dumps(posts, ensure_ascii=False, indent=1), encoding="utf-8")
        (d / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"[hot] DRY RUN saved to {d}: {len(posts)} items, spend {run.spent:.3f} USD")
        return {"status": "dry", "dir": str(d), **report}
    if posts:
        publish.ingest(posts)            # raises after 2 tries; the scheduler counts consecutive failures
        for p in posts:
            db.mark_seen([s["url"] for s in p["sources"]], p["title"], "hot", now.date().isoformat())
    db.kv_set("last_hot_at", now.isoformat())
    return {"status": "done" if posts else "quiet", **report}
