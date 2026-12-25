"""All settings come from environment variables (Railway service variables). Secrets are never logged."""
import os
from pathlib import Path

def _b(name, default="false"):
    return os.environ.get(name, default).strip().lower() in ("1", "true", "yes", "on")

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
TZ = os.environ.get("TZ_NAME", "Europe/Madrid")
PORT = int(os.environ.get("PORT", "8080"))

# THE switch. false = scheduler ticks and logs; nothing is published to the blog, written to the sheet or sent to Telegram.
PUBLISHING_ENABLED = _b("PUBLISHING_ENABLED", "false")
# Only with PUBLISHING_ENABLED=false: run the full pipeline on schedule into /data/dryrun (spends LLM money). Default off.
SCHEDULED_DRY_RUN = _b("SCHEDULED_DRY_RUN", "false")

DIGEST_TIMES = [t.strip() for t in os.environ.get("DIGEST_TIMES", "09:00").split(",") if t.strip()]
HOT_TIMES = [t.strip() for t in os.environ.get("HOT_TIMES", "12:00,15:00,18:00,21:00").split(",") if t.strip()]
DIGEST_GRACE_MIN = int(os.environ.get("DIGEST_GRACE_MIN", "240"))
HOT_GRACE_MIN = int(os.environ.get("HOT_GRACE_MIN", "90"))
RETRY_GAP_MIN = int(os.environ.get("RETRY_GAP_MIN", "20"))
MAX_ATTEMPTS = int(os.environ.get("MAX_ATTEMPTS", "4"))

# --- LLM ---
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "")
WRITE_MODEL = os.environ.get("WRITE_MODEL", "gpt-5.5")          # digest texts
FAST_MODEL = os.environ.get("FAST_MODEL", "gpt-5.4-mini")       # selection, hot texts, fact-check
WRITE_REASONING = os.environ.get("WRITE_REASONING", "medium")
FAST_REASONING = os.environ.get("FAST_REASONING", "low")
# USD per 1M tokens: input, cached input, output (OpenAI standard pricing, checked 2026-12-09)
PRICES = {
    "gpt-5.5": (5.00, 0.50, 30.00),
    "gpt-5.4-mini": (0.75, 0.075, 4.50),
    "gpt-6.2-sol": (2.00, 0.10, 10.00),
    "gpt-5.4": (2.50, 0.25, 15.00),
}
MONTHLY_BUDGET_USD = float(os.environ.get("MONTHLY_BUDGET_USD", "30"))
RUN_BUDGET_DIGEST_USD = float(os.environ.get("RUN_BUDGET_DIGEST_USD", "1.50"))
RUN_BUDGET_HOT_USD = float(os.environ.get("RUN_BUDGET_HOT_USD", "0.30"))
MAX_OUTPUT_TOKENS = int(os.environ.get("MAX_OUTPUT_TOKENS", "24000"))

# --- blog ---
BLOG_URL = os.environ.get("BLOG_URL", "https://aipotok.lovable.app")
INGEST_URL = os.environ.get("INGEST_URL", BLOG_URL + "/api/public/ingest")
INGEST_KEY = os.environ.get("INGEST_KEY", "")

# --- Telegram DM to Stan ---
# false = no Telegram messages at all (digest, alerts); blog and sheet keep working
TELEGRAM_ENABLED = _b("TELEGRAM_ENABLED", "true")
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
STAN_CHAT_ID = os.environ.get("STAN_CHAT_ID", "")

# --- Google Sheet (off until GOOGLE_SA_JSON exists) ---
GOOGLE_SA_JSON = os.environ.get("GOOGLE_SA_JSON", "")
SHEET_ID = os.environ.get("SHEET_ID", "14jtLwX3Vxuq0TEeDHN0GHkRjdOrpfAVFCg2N2cV3nVQ")
SHEET_TAB = os.environ.get("SHEET_TAB", "Дайджест")
SHEET_TAB_ID = int(os.environ.get("SHEET_TAB_ID", "1614371840"))
SHEET_URL = f"https://docs.google.com/spreadsheets/d/{SHEET_ID}/edit"

FIRST_ISSUE_NO = int(os.environ.get("FIRST_ISSUE_NO", "5"))

def secrets():
    return [s for s in (OPENAI_API_KEY, INGEST_KEY, TELEGRAM_BOT_TOKEN, GOOGLE_SA_JSON) if s]

def redact(text):
    text = str(text)
    for s in secrets():
        if len(s) > 8: text = text.replace(s, "***")
    return text
