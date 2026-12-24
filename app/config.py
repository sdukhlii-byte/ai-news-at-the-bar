"""All settings come from env vars. Secrets are read here and nowhere else."""
import os
from datetime import time as dtime
from pathlib import Path

def _b(name, default=False):
    return os.environ.get(name, str(default)).strip().lower() in ("1", "true", "yes", "on")

def _t(s):
    h, m = s.strip().split(":"); return dtime(int(h), int(m))

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
TZ = os.environ.get("TZ", "Europe/Madrid")

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "").strip()

POSTING_ENABLED = _b("POSTING_ENABLED", False)          # THE live switch
MISSED_GRACE_MIN = int(os.environ.get("MISSED_GRACE_MIN", "30"))
WINDOW_START = os.environ.get("WINDOW_START", "10:00")
WINDOW_END = os.environ.get("WINDOW_END", "21:00")

TEXT_MODEL = os.environ.get("TEXT_MODEL", "gpt-5.5")
CHECK_MODEL = os.environ.get("CHECK_MODEL", "gpt-5.4-mini")
IMAGE_MODEL = os.environ.get("IMAGE_MODEL", "gpt-image-2")
IMAGE_QUALITY = os.environ.get("IMAGE_QUALITY", "medium")
SHORT_POST_RATIO = float(os.environ.get("SHORT_POST_RATIO", "0.35"))
WRITER_TRIES = int(os.environ.get("WRITER_TRIES", "3"))
COVER_TRIES = int(os.environ.get("COVER_TRIES", "3"))

def _hours(name, default):
    raw = os.environ.get(name, default).strip()
    out = []
    for part in raw.split(","):
        part = part.strip()
        if part:
            out.append(float(part) if "." in part else int(part))
    return tuple(out) or (1, 2, 4, 6)

QUOTA_BACKOFF_HOURS = _hours("QUOTA_BACKOFF_HOURS", "1,2,4,6")
BACKFILL_MAX_AGE_HOURS = int(os.environ.get("BACKFILL_MAX_AGE_HOURS", "72"))
BACKFILL_MAX_PER_DAY = int(os.environ.get("BACKFILL_MAX_PER_DAY", "2"))

DIGEST_SITE = os.environ.get("DIGEST_SITE", "https://aipotok.lovable.app").rstrip("/")
DIGEST_DIR = os.environ.get("DIGEST_DIR", "")            # optional local YYYY-MM-DD.md folder
PUBLIC_BASE_URL = os.environ.get("PUBLIC_BASE_URL", "").rstrip("/")
PORT = int(os.environ.get("PORT", "8080"))

# one entry per channel; add a channel here (and its env vars) to scale
CHANNELS = {
    "ru": {
        "chat_id": os.environ.get("CHAT_ID_RU", "-1005995692472"),
        "handle": "@ii_novosti_u_stoiki",
        "times": os.environ.get("POST_TIMES_RU", "11:00,19:00"),
        "per_day": int(os.environ.get("POSTS_PER_DAY_RU", "2")),
        "style_sections": ["1", "2", "3", "4", "5", "6", "7", "8", "10", "11", "13"],
        "phrases_file": "used-phrases-ru.json",
    },
    "en": {
        "chat_id": os.environ.get("CHAT_ID_EN", "-1005872772765"),
        "handle": "@ai_news_at_the_bar",
        "times": os.environ.get("POST_TIMES_EN", "11:00,19:00"),
        "per_day": int(os.environ.get("POSTS_PER_DAY_EN", "2")),
        "style_sections": ["12", "13"],
        "phrases_file": "used-phrases-en.json",
    },
}

def slots_for(lang):
    """Times of day (datetime.time) for a channel: explicit list wins, else N evenly inside the window."""
    ch = CHANNELS[lang]
    if ch["times"].strip():
        return sorted(_t(x) for x in ch["times"].split(",") if x.strip())
    n = max(0, ch["per_day"])
    a, b = _t(WINDOW_START), _t(WINDOW_END)
    a_min, b_min = a.hour * 60 + a.minute, b.hour * 60 + b.minute
    if n == 0: return []
    if n == 1: return [dtime(a_min // 60, a_min % 60)]
    step = (b_min - a_min) / (n - 1)
    return [dtime(int(a_min + i * step) // 60, int(a_min + i * step) % 60) for i in range(n)]
