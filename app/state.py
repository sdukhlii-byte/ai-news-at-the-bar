"""Persistent state on the volume: slots done, used digest items, used-phrases journals."""
import json, os, threading, shutil
from datetime import datetime, timedelta
from pathlib import Path
from . import config

_lock = threading.Lock()

def _p(name): return config.DATA_DIR / name


# Digest item IDs that were already published as the approved seed posts (both channels skip them).
PUBLISHED_SEED_ITEMS = {
    "andon": "500a1ad4-773d-453e-9a48-2917ce67060b",
    "pangram": "709562b7-04d2-4e11-bbd7-57753916a491",
}

def seed_journaled():
    return _p("seed_journaled.flag").exists()

def journal_published_seeds():
    """Idempotent: write used_items + used-phrases for the live seed posts onto the volume, once."""
    flag = _p("seed_journaled.flag")
    if flag.exists():
        return False
    from . import formatter
    now = datetime.now().isoformat(timespec="seconds")
    st = load()
    for lang in config.CHANNELS:
        st["used_items"].setdefault(lang, {})
        for iid in PUBLISHED_SEED_ITEMS.values():
            st["used_items"][lang].setdefault(iid, now)
        meta_path = config.ROOT / "seed_posts" / lang / "meta.json"
        if not meta_path.exists():
            continue
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        entry = formatter.journal_entry(f"seed-{lang}", meta["markup"], meta)
        already = {u.get("headline") for u in phrases(lang).get("used", [])}
        if entry["headline"] not in already:
            add_phrase_entry(lang, entry)
    save(st)
    flag.write_text(now + "\n", encoding="utf-8")
    return True


def init():
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    (config.DATA_DIR / "covers").mkdir(exist_ok=True)
    for lang, ch in config.CHANNELS.items():
        dst = _p(ch["phrases_file"])
        if not dst.exists():
            shutil.copy(config.ROOT / "seed" / ch["phrases_file"], dst)
    journal_published_seeds()
    # seed posts: make their covers servable
    sp = config.ROOT / "seed_posts"
    if sp.exists():
        for f in sp.glob("*/cover.png"):
            shutil.copy(f, config.DATA_DIR / "covers" / f"seed_{f.parent.name}.png")

def _read(name, default):
    p = _p(name)
    if not p.exists(): return default
    return json.loads(p.read_text(encoding="utf-8"))

def _write(name, data):
    p = _p(name); tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)

def load(): return _read("state.json", {"slots": {}, "used_items": {}, "sent": [], "palette": {}, "fmt": {}})

def save(st):
    with _lock: _write("state.json", st)

def phrases(lang):
    return _read(config.CHANNELS[lang]["phrases_file"], {"used": []})

def add_phrase_entry(lang, entry):
    d = phrases(lang); d["used"].append(entry); _write(config.CHANNELS[lang]["phrases_file"], d)

def prune(st, days=14):
    cut = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")
    st["slots"] = {k: v for k, v in st["slots"].items() if k[:10] >= cut}
    st["sent"] = st["sent"][-200:]
