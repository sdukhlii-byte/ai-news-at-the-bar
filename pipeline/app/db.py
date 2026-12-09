"""SQLite on the volume: dedup of everything published, slot state, LLM spend, small key/value store."""
import json, re, sqlite3, threading
from datetime import datetime, date
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode
from . import config

_lock = threading.RLock()
_conn = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS items(url TEXT PRIMARY KEY, title TEXT, kind TEXT, date TEXT, added TEXT);
CREATE TABLE IF NOT EXISTS topics(id INTEGER PRIMARY KEY AUTOINCREMENT, text TEXT, kind TEXT, date TEXT);
CREATE TABLE IF NOT EXISTS slots(key TEXT PRIMARY KEY, status TEXT, attempts INTEGER, updated TEXT, error TEXT, info TEXT);
CREATE TABLE IF NOT EXISTS spend(id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, month TEXT, run TEXT, model TEXT, inp INTEGER, cached INTEGER, outp INTEGER, usd REAL);
CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
"""

def conn():
    global _conn
    with _lock:
        if _conn is None:
            config.DATA_DIR.mkdir(parents=True, exist_ok=True)
            _conn = sqlite3.connect(str(config.DATA_DIR / "pipeline.db"), check_same_thread=False, isolation_level=None)
            _conn.executescript(SCHEMA)
        return _conn

def q(sql, args=()):
    with _lock:
        return conn().execute(sql, args).fetchall()

def kv_get(k, default=None):
    r = q("SELECT v FROM kv WHERE k=?", (k,))
    return json.loads(r[0][0]) if r else default

def kv_set(k, v):
    q("INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, json.dumps(v, ensure_ascii=False)))

_DROP_Q = re.compile(r"^(utm_|ref$|ref_src$|s$|t$|fbclid$|gclid$|app_id$|source$)")

def norm_url(u):
    """Canonical form for dedup: no www, no tracking params, no fragment, no trailing slash; twitter.com = x.com."""
    u = (u or "").strip()
    try:
        p = urlsplit(u)
    except ValueError:
        return u.lower()
    host = (p.hostname or "").lower()
    if host.startswith("www."): host = host[4:]
    if host in ("twitter.com", "mobile.twitter.com"): host = "x.com"
    qs = urlencode([(k, v) for k, v in parse_qsl(p.query) if not _DROP_Q.match(k.lower())])
    return urlunsplit(("https", host, p.path.rstrip("/"), qs, "")).lower()

def is_seen(url):
    return bool(q("SELECT 1 FROM items WHERE url=?", (norm_url(url),)))

def mark_seen(urls, title, kind, day=None):
    day = day or date.today().isoformat()
    now = datetime.now().isoformat(timespec="seconds")
    for u in urls or []:
        if u: q("INSERT OR IGNORE INTO items(url,title,kind,date,added) VALUES(?,?,?,?,?)", (norm_url(u), title, kind, day, now))

def add_topic(text, kind, day=None):
    q("INSERT INTO topics(text,kind,date) VALUES(?,?,?)", (text, kind, day or date.today().isoformat()))

def recent_titles(days=10, limit=150):
    rows = q("SELECT title, MAX(date) d FROM items WHERE date >= date('now', ?) GROUP BY title ORDER BY d DESC LIMIT ?", (f"-{days} day", limit))
    tops = q("SELECT text, date FROM topics WHERE date >= date('now', ?) ORDER BY id DESC LIMIT 60", (f"-{days} day",))
    return [f"{d}: {t}" for t, d in rows if t] + [f"{d}: {t}" for t, d in tops]

def counts():
    return {k: n for k, n in q("SELECT kind, COUNT(*) FROM items GROUP BY kind")}

def slot_get(key):
    r = q("SELECT status, attempts, updated, error, info FROM slots WHERE key=?", (key,))
    if not r: return None
    s, a, u, e, i = r[0]
    return {"status": s, "attempts": a, "updated": u, "error": e, "info": json.loads(i) if i else None}

def slot_set(key, status, attempts, error=None, info=None):
    q("INSERT INTO slots(key,status,attempts,updated,error,info) VALUES(?,?,?,?,?,?) ON CONFLICT(key) DO UPDATE SET "
      "status=excluded.status, attempts=excluded.attempts, updated=excluded.updated, error=excluded.error, info=excluded.info",
      (key, status, attempts, datetime.now().isoformat(timespec="seconds"), config.redact(error)[:500] if error else None,
       json.dumps(info, ensure_ascii=False) if info is not None else None))

def last_slots(n=10):
    return [{"key": k, "status": s, "attempts": a, "updated": u, "error": e}
            for k, s, a, u, e in q("SELECT key,status,attempts,updated,error FROM slots ORDER BY updated DESC LIMIT ?", (n,))]

def add_spend(run, model, inp, cached, outp, usd):
    now = datetime.now()
    q("INSERT INTO spend(ts,month,run,model,inp,cached,outp,usd) VALUES(?,?,?,?,?,?,?,?)",
      (now.isoformat(timespec="seconds"), now.strftime("%Y-%m"), run, model, inp, cached, outp, usd))

def month_spend(month=None):
    month = month or datetime.now().strftime("%Y-%m")
    return float(q("SELECT COALESCE(SUM(usd),0) FROM spend WHERE month=?", (month,))[0][0])

def backup():
    """Daily copy of the db on the same volume, 14 kept."""
    dst = config.DATA_DIR / "backups"
    dst.mkdir(exist_ok=True)
    with _lock:
        b = sqlite3.connect(str(dst / f"pipeline-{date.today().isoformat()}.db"))
        conn().backup(b); b.close()
    for o in sorted(dst.glob("pipeline-*.db"))[:-14]: o.unlink()

def import_sent(sent_path, hot_path):
    """Import Добби's sent.json / hot-sent.json (idempotent: INSERT OR IGNORE). Used at seeding and again at cutover."""
    n0 = q("SELECT COUNT(*) FROM items")[0][0]
    if sent_path and sent_path.exists():
        sent = json.loads(sent_path.read_text(encoding="utf-8"))
        for it in sent.get("items", []):
            mark_seen(it.get("urls", []), it.get("title"), "digest", it.get("date"))
        have = {t for (t,) in q("SELECT text FROM topics")}
        for t in sent.get("topics", []):
            if t not in have: add_topic(t, "digest", "2026-12-06")
    if hot_path and hot_path.exists():
        for it in json.loads(hot_path.read_text(encoding="utf-8")):
            mark_seen(it.get("urls") or [it.get("url")], it.get("title"), "hot", it.get("date"))
    return q("SELECT COUNT(*) FROM items")[0][0] - n0

def seed_if_empty():
    """First start: seed everything. Later starts: re-merge seed/*.json (idempotent), so refreshed copies of
    Добби's sent.json / hot-sent.json committed at cutover are picked up by a plain redeploy."""
    d = config.ROOT / "seed"
    if kv_get("seeded"):
        n = import_sent(d / "sent.json", d / "hot-sent.json")
        if n: print(f"[db] merged {n} new urls from seed files")
        return False
    import_sent(d / "sent.json", d / "hot-sent.json")
    extra = d / "issue4-urls.json"   # issue №4 (2026-12-07) is published by Добби; never repeat its items
    if extra.exists():
        for it in json.loads(extra.read_text(encoding="utf-8")):
            mark_seen(it["urls"], it["title"], "digest", "2026-12-07")
    if kv_get("next_issue") is None: kv_set("next_issue", config.FIRST_ISSUE_NO)
    kv_set("seeded", datetime.now().isoformat(timespec="seconds"))
    return True
