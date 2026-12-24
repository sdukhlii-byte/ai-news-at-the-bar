"""Scheduler + tiny HTTP server (/health, /covers/*). POSTING_ENABLED=false => nothing is generated or sent."""
import http.server, json, threading, time, traceback, zoneinfo
from datetime import datetime, timedelta, time as dtime
from . import config, state, jobs, backfill, digest, quota

TZ = zoneinfo.ZoneInfo(config.TZ)
LAST = {"tick": None, "last_error": None}

MAX_SLOT_ATTEMPTS = 3
RETRY_GAP = timedelta(minutes=2)
TRANSIENT_RETRY = timedelta(minutes=20)
CATCHUP_UNTIL = dtime(17, 0)
STARTED_STALE = timedelta(minutes=15)

class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        if self.path == "/health":
            st = state.load()
            used = {k: len(v) for k, v in (st.get("used_items") or {}).items()}
            body = json.dumps({"ok": True, "posting_enabled": config.POSTING_ENABLED, "tz": config.TZ,
                               "now": datetime.now(TZ).isoformat(timespec="seconds"), "last_tick": LAST["tick"],
                               "last_error": LAST["last_error"],
                               "seed_journaled": state.seed_journaled(),
                               "used_items": used,
                               "schedule": {k: [t.strftime("%H:%M") for t in config.slots_for(k)] for k in config.CHANNELS},
                               "slots": {k: (v if isinstance(v, str) else {kk: v.get(kk) for kk in ("status", "attempts", "message_id", "error") if v.get(kk) is not None})
                                         for k, v in sorted((st.get("slots") or {}).items())[-16:]},
                               "quota": quota.snapshot(),
                               "backfill_counts": backfill.counts(),
                               "backfill": backfill.summary()}).encode()
            self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers(); self.wfile.write(body)
        elif self.path.startswith("/covers/") and self.path.endswith(".png") and "/" not in self.path[8:] and ".." not in self.path:
            f = config.DATA_DIR / "covers" / self.path[8:]
            if f.exists():
                self.send_response(200); self.send_header("Content-Type", "image/png"); self.send_header("Cache-Control", "public, max-age=86400"); self.end_headers(); self.wfile.write(f.read_bytes())
            else: self.send_error(404)
        else: self.send_error(404)

def serve():
    http.server.ThreadingHTTPServer(("0.0.0.0", config.PORT), H).serve_forever()

def _parse_dt(s, default=None):
    if not s: return default
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None: dt = dt.replace(tzinfo=TZ)
        return dt
    except ValueError:
        return default

def parse_slot(val):
    """Normalize slot state (legacy strings or dicts) into a dict."""
    if val is None:
        return None
    if isinstance(val, dict):
        rec = dict(val)
        rec.setdefault("status", "retry")
        rec.setdefault("attempts", 1)
        return rec
    if not isinstance(val, str):
        return {"status": "retry", "attempts": 1, "error": str(val)}
    if val.startswith("sent"):
        mid = val.split(":", 1)[1] if ":" in val else ""
        return {"status": "sent", "message_id": mid, "attempts": 1}
    if val == "started":
        return {"status": "started", "attempts": 1}
    if val == "failed" or val.startswith("failed"):
        return {"status": "failed", "attempts": MAX_SLOT_ATTEMPTS, "error": val}
    if val.startswith("retry"):
        n = 1
        if ":" in val:
            try: n = int(val.split(":")[-1])
            except ValueError: n = 1
        return {"status": "retry", "attempts": n}
    return {"status": "retry", "attempts": 1, "error": val}

def in_grace(now, slot_dt, grace_min=None):
    grace = timedelta(minutes=grace_min if grace_min is not None else config.MISSED_GRACE_MIN)
    return slot_dt <= now <= slot_dt + grace

def should_attempt(rec, now, slot_dt, grace_min=None):
    """Return 'run', 'skip', or 'wait' for a slot inside its grace window."""
    if rec is None:
        return "run"
    if rec.get("status") == "sent":
        return "skip"
    if rec.get("status") == "started":
        at = _parse_dt(rec.get("at"))
        if at is None or now - at >= STARTED_STALE:
            return "run"  # previous process likely died mid-job
        return "wait"
    attempts = int(rec.get("attempts") or 0)
    if attempts >= MAX_SLOT_ATTEMPTS:
        return "skip"
    nxt = _parse_dt(rec.get("next_try"))
    if nxt and now < nxt:
        return "wait"
    return "run"

def should_catchup(rec, now, slot_dt, catchup_until=CATCHUP_UNTIL, grace_min=None):
    """Same-day failed slot after its grace window, before 17:00 local, not yet catch-up-attempted."""
    if rec is None:
        return False
    if rec.get("status") == "sent" or rec.get("catchup_attempted"):
        return False
    if rec.get("status") not in ("failed", "retry"):
        return False
    if now.date() != slot_dt.date() or slot_dt >= now:
        return False
    if now.time() >= catchup_until:
        return False
    if in_grace(now, slot_dt, grace_min):
        return False
    return True

def due(now):
    """Yield (lang, key, slot_dt) for slots that started within the grace window."""
    for lang in config.CHANNELS:
        for t in config.slots_for(lang):
            slot = datetime.combine(now.date(), t, tzinfo=TZ)
            if in_grace(now, slot):
                yield lang, f"{slot:%Y-%m-%d %H:%M} {lang}", slot

def _run_slot(st, lang, key, now, *, catchup=False):
    rec = parse_slot(st["slots"].get(key)) or {"status": "retry", "attempts": 0}
    attempts = int(rec.get("attempts") or 0) + 1
    st["slots"][key] = {"status": "started", "attempts": attempts, "at": now.isoformat(timespec="seconds"),
                        "catchup_attempted": bool(catchup or rec.get("catchup_attempted"))}
    state.save(st)
    try:
        meta, res = jobs.publish(lang, st)
        st["slots"][key] = {"status": "sent", "message_id": res.get("message_id"),
                            "attempts": attempts, "at": datetime.now(TZ).isoformat(timespec="seconds"),
                            "item": meta["item"]["url"],
                            "catchup_attempted": bool(catchup or rec.get("catchup_attempted"))}
        print(f"[slot] {key} sent message_id={res.get('message_id')} item={meta['item']['url']}", flush=True)
        if LAST["last_error"] and LAST["last_error"].startswith(key):
            LAST["last_error"] = None
        return True
    except Exception as e:
        err = f"{key}: {e}"[:400]
        if isinstance(e, jobs.TransientError) or backfill.is_quota_error(e) or quota.is_transient_openai_error(e):
            # External outage (e.g. OpenAI credits exhausted): do not burn attempts, retry later.
            retry_at = quota.blocked_until() or (datetime.now(TZ) + TRANSIENT_RETRY)
            st["slots"][key] = {"status": "retry", "attempts": attempts - 1, "error": err, "transient": True,
                                "at": datetime.now(TZ).isoformat(timespec="seconds"),
                                "next_try": retry_at.isoformat(timespec="seconds"),
                                "catchup_attempted": bool(rec.get("catchup_attempted"))}
            LAST["last_error"] = err
            print(f"[slot] {key} TRANSIENT (will retry): {str(e)[:200]}", flush=True)
            return False
        status = "failed" if (attempts >= MAX_SLOT_ATTEMPTS or catchup) else "retry"
        nxt = (datetime.now(TZ) + RETRY_GAP).isoformat(timespec="seconds")
        st["slots"][key] = {"status": status, "attempts": attempts, "error": err,
                            "at": datetime.now(TZ).isoformat(timespec="seconds"),
                            "next_try": nxt, "catchup_attempted": bool(catchup or rec.get("catchup_attempted"))}
        LAST["last_error"] = err
        print(f"[slot] {key} {status.upper()} (attempt {attempts}): {e}", flush=True)
        traceback.print_exc()
        return False
    finally:
        state.prune(st); state.save(st)

def catchup_failed_slots(now=None):
    """Publish a same-day morning slot that already failed, once, if it is still before 17:00."""
    now = now or datetime.now(TZ)
    if not config.POSTING_ENABLED:
        return
    if quota.is_blocked(now):
        return
    st = state.load()
    for lang in config.CHANNELS:
        for t in config.slots_for(lang):
            slot = datetime.combine(now.date(), t, tzinfo=TZ)
            key = f"{slot:%Y-%m-%d %H:%M} {lang}"
            rec = parse_slot(st["slots"].get(key))
            if not should_catchup(rec, now, slot):
                continue
            print(f"[slot] {key} catch-up of a failed slot before 17:00", flush=True)
            _run_slot(st, lang, key, now, catchup=True)
            st = state.load()

def tick():
    now = datetime.now(TZ); st = state.load()
    if config.POSTING_ENABLED:
        catchup_failed_slots(now)
        st = state.load()
    for lang, key, slot in due(now):
        rec = parse_slot(st["slots"].get(key))
        decision = should_attempt(rec, now, slot)
        if decision != "run":
            continue
        if not config.POSTING_ENABLED:
            print(f"[slot] {key} due, POSTING_ENABLED=false -> nothing generated, nothing sent", flush=True)
            continue
        if quota.is_blocked(now):
            until = quota.blocked_until(now)
            print(f"[slot] {key} due, OpenAI quota backoff until {until.isoformat(timespec='seconds')} -> skip", flush=True)
            continue
        _run_slot(st, lang, key, now, catchup=False)
        st = state.load()
    if config.POSTING_ENABLED:
        try:
            st = state.load()
            backfill.expire_stale(now, TZ)
            backfill.scan_new_digest_items(st, TZ, now)
            backfill.register_owed_slots(st, TZ, now)
            backfill.reconcile_owed(st)
            backfill.process(st, TZ, now, jobs.publish_item)
        except Exception as e:
            LAST["last_error"] = f"backfill: {e}"[:400]; print("backfill error:", e, flush=True)
    LAST["tick"] = now.isoformat(timespec="seconds")

def main():
    state.init()
    try:
        n = backfill.seed_from_file()
        if n: print(f"backfill: seeded {n} entries", flush=True)
    except Exception as e:
        print("backfill seed failed:", e, flush=True)
    threading.Thread(target=serve, daemon=True).start()
    print(f"started tz={config.TZ} posting_enabled={config.POSTING_ENABLED} schedule=" +
          json.dumps({k: [t.strftime('%H:%M') for t in config.slots_for(k)] for k in config.CHANNELS}), flush=True)
    while True:
        try: tick()
        except Exception as e:
            LAST["last_error"] = str(e)[:400]; print("tick error:", e, flush=True); traceback.print_exc()
        time.sleep(20)

if __name__ == "__main__": main()
