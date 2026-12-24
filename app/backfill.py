"""Backfill queue: extra posts for slots that were missed, paced through daytime hours.

The queue lives on the volume (DATA_DIR/backfill.json) so it survives redeploys.
Entry: {"lang", "item_id", "title", "planned_at" (ISO, Madrid), "queued_at",
        "status": queued|sent|skipped|failed|expired,
        "attempts", "note", "message_id"}
Rules:
- only 10:00-22:00 Madrid; never at night
- at least MIN_GAP_MIN minutes from any other post in the same channel (regular slot or earlier backfill)
- regular 11:00 / 19:00 slots keep working; backfill entries are planned in the gaps
- an item already used by that channel is skipped (no duplicates)
- OpenAI quota exhaustion trips a global cooldown; entries stay queued and do not burn attempts
- queued items older than BACKFILL_MAX_AGE_HOURS are expired instead of publishing stale news
- at most BACKFILL_MAX_PER_DAY backfill posts per channel per calendar day
"""
import json, os
from datetime import datetime, timedelta, time as dtime
from . import config, state, digest, quota

DAY_START = dtime(10, 0)
DAY_END = dtime(22, 0)
MIN_GAP_MIN = 90
MAX_ATTEMPTS = 3

def _p(): return config.DATA_DIR / "backfill.json"

def load():
    p = _p()
    if not p.exists(): return {"entries": []}
    return json.loads(p.read_text(encoding="utf-8"))

def save(q):
    p = _p(); tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(q, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)

def _dt(s):
    d = datetime.fromisoformat(s)
    return d

def _aware(d, tz):
    if d.tzinfo is None:
        return d.replace(tzinfo=tz)
    return d

def in_daytime(now):
    return DAY_START <= now.time() < DAY_END

def is_quota_error(e):
    """True for billing/quota exhaustion (not a transient rate-limit 429)."""
    return quota.is_quota_exhausted_error(e)

def add(lang, item_id, title, planned_at, note=""):
    q = load()
    for e in q["entries"]:
        if e["lang"] == lang and e["item_id"] == item_id:
            return False
    q["entries"].append({"lang": lang, "item_id": item_id, "title": title, "planned_at": planned_at,
                         "queued_at": datetime.now().isoformat(timespec="seconds"),
                         "status": "queued", "attempts": 0, "note": note})
    save(q)
    return True

def seed_from_file():
    """Merge repo seed queue (seed/backfill.json) into the volume queue once per entry."""
    src = config.ROOT / "seed" / "backfill.json"
    if not src.exists(): return 0
    n = 0
    for e in json.loads(src.read_text(encoding="utf-8")).get("entries", []):
        if add(e["lang"], e["item_id"], e.get("title", ""), e["planned_at"], e.get("note", "")):
            n += 1
            if e.get("owed_slot"):
                q = load()
                for x in q["entries"]:
                    if x["lang"] == e["lang"] and x["item_id"] == e["item_id"]:
                        x["owed_slot"] = e["owed_slot"]
                save(q)
    return n

def summary():
    q = load()
    out = []
    for e in sorted(q["entries"], key=lambda x: x.get("planned_at") or ""):
        out.append({k: e.get(k) for k in ("lang", "planned_at", "queued_at", "status", "title", "message_id", "attempts", "note") if e.get(k) is not None})
    return out

def counts():
    q = load()
    out = {"queued": 0, "sent": 0, "skipped": 0, "failed": 0, "expired": 0, "total": 0}
    for e in q.get("entries", []):
        status = e.get("status") or "queued"
        out["total"] += 1
        if status in out:
            out[status] += 1
        else:
            out[status] = out.get(status, 0) + 1
    return out

def clear_queued():
    """Drop queued entries. Sent/failed/expired history is kept."""
    q = load()
    keep, dropped = [], 0
    for e in q["entries"]:
        if e.get("status") == "queued":
            dropped += 1
            continue
        keep.append(e)
    q["entries"] = keep
    save(q)
    print(f"[backfill] cleared {dropped} queued entries", flush=True)
    return dropped

def _channel_post_times(st, lang, tz):
    """Times of posts already sent in this channel (from state.sent) plus planned regular slots today/tomorrow."""
    out = []
    for s in st.get("sent", []):
        if s.get("lang") == lang and s.get("at"):
            try:
                d = datetime.fromisoformat(s["at"])
                if d.tzinfo is None: d = d.replace(tzinfo=tz)
                out.append(d)
            except ValueError:
                pass
    return out

def next_free_time(st, lang, after, tz, extra_busy=()):
    """Earliest daytime time >= after that is >= MIN_GAP_MIN from every post/planned time of this channel."""
    gap = timedelta(minutes=MIN_GAP_MIN)
    busy = _channel_post_times(st, lang, tz) + list(extra_busy)
    # regular slots for the next 3 days
    for day in range(0, 4):
        d = (after + timedelta(days=day)).date()
        for t in config.slots_for(lang):
            busy.append(datetime.combine(d, t, tzinfo=tz))
    cand = after
    for _ in range(400):
        if cand.time() < DAY_START:
            cand = datetime.combine(cand.date(), DAY_START, tzinfo=tz)
        if cand.time() >= DAY_END:
            cand = datetime.combine(cand.date() + timedelta(days=1), DAY_START, tzinfo=tz)
            continue
        clash = [b for b in busy if abs((b - cand).total_seconds()) < gap.total_seconds()]
        if not clash:
            return cand
        cand = max(clash) + gap
    return cand

def _entry_age_ref(e, tz):
    """Oldest known timestamp for a queued item: news/slot age, not a postponed retry time."""
    times = []
    for key in ("queued_at", "planned_at"):
        raw = e.get(key)
        if not raw:
            continue
        try:
            times.append(_aware(_dt(raw), tz))
        except ValueError:
            pass
    owed = e.get("owed_slot") or ""
    try:
        date_s, time_s, _lang = owed.split(" ")
        times.append(datetime.fromisoformat(f"{date_s}T{time_s}").replace(tzinfo=tz))
    except ValueError:
        pass
    return min(times) if times else None

def expire_stale(now, tz=None, max_age_hours=None):
    """Mark queued items older than the configured age as expired. Returns how many expired."""
    tz = tz or now.tzinfo
    max_age_hours = config.BACKFILL_MAX_AGE_HOURS if max_age_hours is None else max_age_hours
    cutoff = now - timedelta(hours=max_age_hours)
    q = load()
    n = 0
    for e in q["entries"]:
        if e.get("status") != "queued":
            continue
        ref = _entry_age_ref(e, tz)
        if ref is None or ref > cutoff:
            continue
        e["status"] = "expired"
        e["note"] = ((e.get("note") or "") + f" | expired: older than {max_age_hours}h").strip(" |")
        n += 1
    if n:
        save(q)
        print(f"[backfill] expired {n} stale queued entries (>{max_age_hours}h)", flush=True)
    return n

def _sent_backfill_today(st, lang, now, tz):
    today = now.date()
    n = 0
    seen = set()
    for e in load().get("entries", []):
        if e.get("lang") != lang or e.get("status") != "sent":
            continue
        raw = e.get("sent_at") or e.get("planned_at")
        if not raw:
            continue
        try:
            d = _aware(_dt(raw), tz)
        except ValueError:
            continue
        if d.date() == today:
            n += 1
            if e.get("message_id") is not None:
                seen.add(e.get("message_id"))
    for s in st.get("sent", []):
        if s.get("lang") != lang or s.get("kind") != "backfill" or not s.get("at"):
            continue
        if s.get("message_id") in seen:
            continue
        try:
            d = _aware(datetime.fromisoformat(s["at"]), tz)
        except ValueError:
            continue
        if d.date() == today:
            n += 1
    return n

def scan_new_digest_items(st, tz, now):
    """Auto-queue digest items that appear after the baseline snapshot (e.g. catch-up issue No.4)."""
    q = load()
    try:
        ids = [i["id"] for i in digest.list_items(60)]
    except Exception as e:
        print("[backfill] digest scan failed:", e, flush=True)
        return 0
    known = set(q.get("known_digest_ids", []))
    if not q.get("baseline_done"):
        q["known_digest_ids"] = ids
        q["baseline_done"] = True
        save(q)
        print(f"[backfill] baseline: {len(ids)} digest items known, none queued", flush=True)
        return 0
    new = [i for i in ids if i not in known]
    if not new:
        return 0
    added = 0
    for iid in reversed(new):   # oldest of the new ones first
        for lang in config.CHANNELS:
            if iid in (st.get("used_items", {}).get(lang) or {}):
                continue
            if any(e["lang"] == lang and e["item_id"] == iid for e in q["entries"]):
                continue
            planned = [ _dt(e["planned_at"]) for e in q["entries"] if e["lang"] == lang and e["status"] == "queued"]
            start = max([now] + planned) if planned else now
            t = next_free_time(st, lang, start, tz, extra_busy=planned)
            try:
                title = digest.load_item({"id": iid, "url": f"{config.DIGEST_SITE}/post/{iid}"}).get("title", "")
            except Exception:
                title = ""
            q["entries"].append({"lang": lang, "item_id": iid, "title": title, "planned_at": t.isoformat(timespec="minutes"),
                                 "queued_at": now.isoformat(timespec="seconds"),
                                 "status": "queued", "attempts": 0, "note": "auto: new digest item"})
            added += 1
    q["known_digest_ids"] = sorted(known | set(ids))
    save(q)
    if added: print(f"[backfill] auto-queued {added} entries for {len(new)} new digest items", flush=True)
    return added

def process(st, tz, now, publish_item):
    """Send at most one due backfill entry per tick. publish_item(lang, st, item_id) -> (meta, res)."""
    expire_stale(now, tz)
    if quota.is_blocked(now):
        until = quota.blocked_until(now)
        print(f"[backfill] skipped: OpenAI quota backoff until {until.isoformat(timespec='seconds')}", flush=True)
        return
    if not in_daytime(now):
        return
    q = load()
    due = [e for e in q["entries"] if e["status"] == "queued" and _aware(_dt(e["planned_at"]), tz) <= now]
    due.sort(key=lambda e: e["planned_at"])
    for e in due:
        lang = e["lang"]
        if e["item_id"] and e["item_id"] in (st.get("used_items", {}).get(lang) or {}):
            e["status"] = "skipped"; e["note"] = (e.get("note", "") + " | already in channel").strip(" |")
            save(q); print(f"[backfill] {lang} {e['item_id'][:8]} already published, skipped", flush=True)
            continue
        if _sent_backfill_today(st, lang, now, tz) >= config.BACKFILL_MAX_PER_DAY:
            print(f"[backfill] {lang} daily cap {config.BACKFILL_MAX_PER_DAY} reached, leaving queued", flush=True)
            continue
        # spacing: don't post if this channel had any post in the last MIN_GAP_MIN, or a regular slot is within MIN_GAP_MIN
        busy = _channel_post_times(st, lang, tz)
        for day in (-1, 0, 1):
            d = (now + timedelta(days=day)).date()
            for t in config.slots_for(lang):
                busy.append(datetime.combine(d, t, tzinfo=tz))
        if any(abs((b - now).total_seconds()) < MIN_GAP_MIN * 60 for b in busy):
            continue
        try:
            meta, res = publish_item(lang, st, e["item_id"])
            e["status"] = "sent"; e["message_id"] = res.get("message_id")
            e["sent_at"] = now.isoformat(timespec="seconds")
            save(q)
            print(f"[backfill] {lang} sent message_id={res.get('message_id')} item={meta['item']['url']}", flush=True)
        except Exception as ex:
            if is_quota_error(ex) or quota.is_quota_exhausted_error(ex):
                if not quota.is_blocked(now):
                    quota.trip(ex, now)
                e["error"] = str(ex)[:200]
                until = quota.blocked_until(now)
                print(f"[backfill] {lang} quota exhausted; global backoff"
                      + (f" until {until.isoformat(timespec='seconds')}" if until else ""), flush=True)
            elif quota.is_transient_openai_error(ex):
                e["error"] = str(ex)[:200]
                e["planned_at"] = (now + timedelta(minutes=20)).isoformat(timespec="minutes")
                print(f"[backfill] {lang} postponed (transient API): retry at {e['planned_at']}", flush=True)
            else:
                e["attempts"] = int(e.get("attempts") or 0) + 1
                e["error"] = str(ex)[:300]
                if e["attempts"] >= MAX_ATTEMPTS:
                    e["status"] = "failed"
                else:
                    e["planned_at"] = (now + timedelta(minutes=30)).isoformat(timespec="minutes")
                print(f"[backfill] {lang} {e['item_id'][:8]} failed attempt {e['attempts']}: {str(ex)[:200]}", flush=True)
            save(q)
        return   # one per tick

OWED_SINCE = "2026-12-06"

def register_owed_slots(st, tz, now):
    """A regular slot that ended (grace over) without a post becomes a backfill entry (item chosen at send time)."""
    q = load()
    changed, added = False, 0
    for key, val in (st.get("slots") or {}).items():
        try:
            date_s, time_s, lang = key.split(" ")
            slot_dt = datetime.fromisoformat(f"{date_s}T{time_s}").replace(tzinfo=tz)
        except ValueError:
            continue
        if date_s < OWED_SINCE or lang not in config.CHANNELS:
            continue
        rec = val if isinstance(val, dict) else {"status": str(val)}
        status = rec.get("status", "")
        if str(status).startswith("sent"):
            continue
        grace_end = slot_dt + timedelta(minutes=config.MISSED_GRACE_MIN)
        if now <= grace_end:
            continue
        if any(e.get("owed_slot") == key for e in q["entries"]):
            continue
        planned = [_dt(e["planned_at"]) for e in q["entries"] if e["lang"] == lang and e["status"] == "queued"]
        start = max([now] + planned)
        t = next_free_time(st, lang, start, tz, extra_busy=planned)
        q["entries"].append({"lang": lang, "item_id": "", "title": "(next unused digest item)", "planned_at": t.isoformat(timespec="minutes"),
                             "queued_at": now.isoformat(timespec="seconds"),
                             "status": "queued", "attempts": 0, "note": f"owed: slot {key} ended without a post", "owed_slot": key,
                             "auto_owed": True})
        added += 1; changed = True
    if changed:
        save(q)
        print(f"[backfill] registered {added} owed slot(s)", flush=True)
    return added

def reconcile_owed(st):
    """Drop auto-registered owed entries whose slot has since been sent (e.g. caught up later)."""
    q = load()
    slots = st.get("slots") or {}
    keep, dropped = [], 0
    for e in q["entries"]:
        key = e.get("owed_slot")
        if key and e.get("auto_owed") and e["status"] == "queued":
            rec = slots.get(key)
            status = rec.get("status", "") if isinstance(rec, dict) else str(rec or "")
            if str(status).startswith("sent"):
                dropped += 1
                continue
        keep.append(e)
    if dropped:
        q["entries"] = keep
        save(q)
        print(f"[backfill] dropped {dropped} owed entries whose slot was sent later", flush=True)
