"""Madrid-time scheduler + /health. PUBLISHING_ENABLED=false => slots are logged as 'disabled', nothing runs or goes out."""
import http.server, json, threading, time, traceback, zoneinfo
from datetime import datetime, timedelta
from . import config, db, llm, pipeline, publish

TZ = zoneinfo.ZoneInfo(config.TZ)
JOB = threading.Lock()
LAST = {"tick": None, "last_error": None, "last_result": None, "openai": None}
DONE = ("done", "quiet", "failed", "disabled", "dry", "budget")

def slots_today(now):
    out = []
    for kind, times, grace in (("digest", config.DIGEST_TIMES, config.DIGEST_GRACE_MIN), ("hot", config.HOT_TIMES, config.HOT_GRACE_MIN)):
        for t in times:
            h, m = map(int, t.split(":"))
            dt = now.replace(hour=h, minute=m, second=0, microsecond=0)
            out.append((kind, t, dt, dt + timedelta(minutes=grace), f"{kind}:{dt.date().isoformat()}:{t}"))
    return out

def _once(key, text):
    """Send an alert at most once per key (e.g. per day or per month)."""
    sent = db.kv_get("alerts", {})
    if key in sent: return
    publish.notify(text)
    sent[key] = datetime.now().isoformat(timespec="seconds")
    db.kv_set("alerts", dict(list(sent.items())[-50:]))

def run_slot(kind, key, attempts):
    db.slot_set(key, "running", attempts)
    dry = not config.PUBLISHING_ENABLED
    try:
        res = (pipeline.run_digest if kind == "digest" else pipeline.run_hot)(dry=dry)
        db.slot_set(key, res["status"], attempts + 1, info={k: res.get(k) for k in ("items", "candidates", "spend_usd", "dir")})
        LAST["last_result"] = {"slot": key, "status": res["status"], "items": res.get("items"), "spend_usd": res.get("spend_usd")}
        LAST["openai"] = "ok"
        if kind == "hot": db.kv_set("hot_fail_streak", 0)
        print(f"[slot] {key} -> {res['status']} items={res.get('items')} spend={res.get('spend_usd')}")
    except llm.QuotaError as e:
        LAST["openai"] = str(e)
        db.slot_set(key, "quota", attempts, error=str(e))     # temporary: not counted as an attempt
        print(f"[slot] {key} waiting: {e}")
        _once("quota:" + datetime.now(TZ).date().isoformat(),
              "AI Поток на Railway: у OpenAI кончились кредиты, выпуски ждут пополнения. Повторю сам после пополнения.")
    except llm.BudgetError as e:
        db.slot_set(key, "budget", attempts, error=str(e))
        print(f"[slot] {key} stopped: {e}")
        if "monthly" in str(e):
            _once("budget:" + datetime.now(TZ).strftime("%Y-%m"),
                  f"AI Поток на Railway: достигнут месячный лимит на LLM ({config.MONTHLY_BUDGET_USD:.0f} USD). До конца месяца выпуски не генерируются.")
    except Exception as e:
        err = config.redact(f"{type(e).__name__}: {e}")[:400]
        LAST["last_error"] = {"slot": key, "error": err, "at": datetime.now(TZ).isoformat(timespec="seconds")}
        n = attempts + 1
        db.slot_set(key, "failed" if n >= config.MAX_ATTEMPTS else "retry", n, error=err)
        print(f"[slot] {key} attempt {n} failed: {err}")
        traceback.print_exc()
        if kind == "hot" and "ingest" in err:
            streak = db.kv_get("hot_fail_streak", 0) + 1
            db.kv_set("hot_fail_streak", streak)
            if streak == 2:
                publish.notify("AI Поток: горячие новости не публикуются в блог второй раз подряд. Проверь сайт или ключ ingest.")
        if kind == "digest" and n >= config.MAX_ATTEMPTS:
            publish.notify(f"AI Поток: утренний дайджест сегодня не собрался после {n} попыток.")
    finally:
        JOB.release()

def tick():
    now = datetime.now(TZ)
    LAST["tick"] = now.isoformat(timespec="seconds")
    if now.hour >= 4 and db.kv_get("last_backup") != now.date().isoformat():
        try: db.backup(); db.kv_set("last_backup", now.date().isoformat())
        except Exception as e: print(f"[backup] {e}")
    for kind, t, start, end, key in slots_today(now):
        if not (start <= now <= end): continue
        rec = db.slot_get(key)
        if rec and rec["status"] in DONE: continue
        if rec and rec["status"] == "running": continue
        if rec and rec.get("updated"):
            upd = datetime.fromisoformat(rec["updated"]).replace(tzinfo=TZ)
            if now - upd < timedelta(minutes=config.RETRY_GAP_MIN): continue
        if not config.PUBLISHING_ENABLED and not config.SCHEDULED_DRY_RUN:
            db.slot_set(key, "disabled", 0)
            print(f"[slot] {key} due, PUBLISHING_ENABLED=false -> nothing generated, nothing published")
            continue
        if not JOB.acquire(blocking=False): continue
        threading.Thread(target=run_slot, args=(kind, key, (rec or {}).get("attempts", 0)), daemon=True).start()

def next_slots(now, n=5):
    out = []
    for d in range(3):
        for kind, t, start, end, key in slots_today(now + timedelta(days=d)):
            if start > now: out.append(f"{start.strftime('%a %d %b %H:%M')} {kind}")
    return out[:n]

class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        if self.path != "/health":
            self.send_error(404); return
        now = datetime.now(TZ)
        body = json.dumps({
            "ok": True, "publishing_enabled": config.PUBLISHING_ENABLED, "scheduled_dry_run": config.SCHEDULED_DRY_RUN,
            "tz": config.TZ, "now": now.isoformat(timespec="seconds"), "last_tick": LAST["tick"],
            "schedule": {"digest": config.DIGEST_TIMES, "hot": config.HOT_TIMES}, "next": next_slots(now),
            "models": {"write": config.WRITE_MODEL, "fast": config.FAST_MODEL},
            "budget": {"month_usd": round(db.month_spend(), 3), "cap_usd": config.MONTHLY_BUDGET_USD,
                       "run_cap_digest": config.RUN_BUDGET_DIGEST_USD, "run_cap_hot": config.RUN_BUDGET_HOT_USD},
            "wired": {"openai_key": bool(config.OPENAI_API_KEY), "ingest_key": bool(config.INGEST_KEY),
                      "telegram_dm": bool(config.TELEGRAM_ENABLED and config.TELEGRAM_BOT_TOKEN and config.STAN_CHAT_ID), "sheets": publish.sheets_enabled()},
            "openai": LAST["openai"], "dedup": db.counts(), "next_issue": db.kv_get("next_issue"),
            "last_result": LAST["last_result"], "last_error": LAST["last_error"], "recent_slots": db.last_slots(8),
        }, ensure_ascii=False).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json; charset=utf-8"); self.end_headers(); self.wfile.write(body)

def main():
    if db.seed_if_empty(): print(f"[db] seeded: {db.counts()}, next issue {db.kv_get('next_issue')}")
    for r in db.last_slots(50):
        if r["status"] == "running": db.slot_set(r["key"], "retry", r["attempts"], error="interrupted by restart")
    print(f"[start] publishing_enabled={config.PUBLISHING_ENABLED} scheduled_dry_run={config.SCHEDULED_DRY_RUN} "
          f"digest={config.DIGEST_TIMES} hot={config.HOT_TIMES} tz={config.TZ} sheets={publish.sheets_enabled()} "
          f"telegram_dm={bool(config.TELEGRAM_ENABLED and config.TELEGRAM_BOT_TOKEN and config.STAN_CHAT_ID)} budget={config.MONTHLY_BUDGET_USD}")
    threading.Thread(target=lambda: http.server.ThreadingHTTPServer(("0.0.0.0", config.PORT), H).serve_forever(), daemon=True).start()
    while True:
        try: tick()
        except Exception as e:
            LAST["last_error"] = {"tick": config.redact(e)[:300]}; traceback.print_exc()
        time.sleep(30)

if __name__ == "__main__":
    main()
