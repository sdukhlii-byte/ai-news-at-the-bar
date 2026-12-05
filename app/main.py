"""Scheduler + tiny HTTP server (/health, /covers/*). POSTING_ENABLED=false => nothing is generated or sent."""
import http.server, json, threading, time, traceback, zoneinfo
from datetime import datetime, timedelta
from . import config, state, jobs

TZ = zoneinfo.ZoneInfo(config.TZ)
_seen = set()   # slots already logged/handled in this process
LAST = {"tick": None, "last_error": None}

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
                               "schedule": {k: [t.strftime("%H:%M") for t in config.slots_for(k)] for k in config.CHANNELS}}).encode()
            self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers(); self.wfile.write(body)
        elif self.path.startswith("/covers/") and self.path.endswith(".png") and "/" not in self.path[8:] and ".." not in self.path:
            f = config.DATA_DIR / "covers" / self.path[8:]
            if f.exists():
                self.send_response(200); self.send_header("Content-Type", "image/png"); self.send_header("Cache-Control", "public, max-age=86400"); self.end_headers(); self.wfile.write(f.read_bytes())
            else: self.send_error(404)
        else: self.send_error(404)

def serve():
    http.server.ThreadingHTTPServer(("0.0.0.0", config.PORT), H).serve_forever()

def due(now):
    """Yield (lang, key, slot_dt) for slots that started within the grace window."""
    for lang in config.CHANNELS:
        for t in config.slots_for(lang):
            slot = datetime.combine(now.date(), t, tzinfo=TZ)
            if slot <= now <= slot + timedelta(minutes=config.MISSED_GRACE_MIN):
                yield lang, f"{slot:%Y-%m-%d %H:%M} {lang}", slot

def tick():
    now = datetime.now(TZ); st = state.load()
    for lang, key, slot in due(now):
        if key in _seen or key in st["slots"]: continue
        _seen.add(key)
        if not config.POSTING_ENABLED:
            print(f"[slot] {key} due, POSTING_ENABLED=false -> nothing generated, nothing sent", flush=True); continue
        st["slots"][key] = "started"; state.save(st)      # mark first: a crash must never double-post
        try:
            meta, res = jobs.publish(lang, st)
            st["slots"][key] = f"sent:{res.get('message_id')}"
            print(f"[slot] {key} sent message_id={res.get('message_id')} item={meta['item']['url']}", flush=True)
        except Exception as e:
            st["slots"][key] = "failed"; LAST["last_error"] = f"{key}: {e}"[:300]
            print(f"[slot] {key} FAILED: {e}", flush=True); traceback.print_exc()
        state.prune(st); state.save(st)
    LAST["tick"] = now.isoformat(timespec="seconds")

def main():
    state.init()
    threading.Thread(target=serve, daemon=True).start()
    print(f"started tz={config.TZ} posting_enabled={config.POSTING_ENABLED} schedule=" +
          json.dumps({k: [t.strftime('%H:%M') for t in config.slots_for(k)] for k in config.CHANNELS}), flush=True)
    while True:
        try: tick()
        except Exception as e:
            LAST["last_error"] = str(e)[:300]; print("tick error:", e, flush=True)
        time.sleep(20)

if __name__ == "__main__": main()
