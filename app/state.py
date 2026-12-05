"""Persistent state on the volume: slots done, used digest items, used-phrases journals."""
import json, os, threading, shutil
from datetime import datetime, timedelta
from pathlib import Path
from . import config

_lock = threading.Lock()

def _p(name): return config.DATA_DIR / name

def init():
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    (config.DATA_DIR / "covers").mkdir(exist_ok=True)
    for lang, ch in config.CHANNELS.items():
        dst = _p(ch["phrases_file"])
        if not dst.exists():
            shutil.copy(config.ROOT / "seed" / ch["phrases_file"], dst)
    # seed posts (test posts awaiting approval): make their covers servable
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
