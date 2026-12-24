"""Global OpenAI quota / billing circuit breaker.

Insufficient-quota and credit-balance-exhausted 429s are account-level: retrying
immediately cannot succeed. This module persists a cooldown on the volume so
every OpenAI call (slots, backfill, text, image) waits, including across restarts.
Transient rate-limit 429s are classified separately and do not trip this breaker.
"""
import json, os, threading
from datetime import datetime, timedelta, timezone
from . import config

_lock = threading.Lock()

QUOTA_MARKERS = (
    "insufficient_quota",
    "credit_balance_exhausted",
    "billing_hard_limit_reached",
    "billing_not_active",
    "exceeded your current quota",
    "check your plan and billing",
)
RATE_LIMIT_MARKERS = (
    "rate_limit_exceeded",
    "rate_limit_error",
    "rate limit reached",
    "too many requests",
)

class QuotaBlocked(RuntimeError):
    """Raised when a call is refused because the global quota cooldown is active."""


def _p():
    return config.DATA_DIR / "openai_quota.json"


def _now(now=None):
    if now is not None:
        if now.tzinfo is None:
            return now.replace(tzinfo=timezone.utc)
        return now
    return datetime.now(timezone.utc)


def _parse(s):
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _empty():
    return {"failures": 0, "until": None, "tripped_at": None, "last_error": None, "last_success_at": None}


def load():
    p = _p()
    if not p.exists():
        return _empty()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return _empty()
    out = _empty()
    out.update({k: data.get(k) for k in out})
    out["failures"] = int(out.get("failures") or 0)
    return out


def save(st):
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    p = _p()
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def backoff_hours():
    hours = list(getattr(config, "QUOTA_BACKOFF_HOURS", None) or (1, 2, 4, 6))
    return hours or [1, 2, 4, 6]


def classify_http(code, body):
    """Return 'quota', 'rate_limit', or None for an OpenAI HTTP error."""
    text = (body or "").lower()
    if any(m in text for m in QUOTA_MARKERS):
        return "quota"
    if code == 429 or any(m in text for m in RATE_LIMIT_MARKERS):
        return "rate_limit"
    return None


def is_quota_exhausted_error(e):
    if isinstance(e, QuotaBlocked):
        return True
    s = str(e).lower()
    if "quota backoff" in s or "quota cooldown" in s:
        return True
    return any(m in s for m in QUOTA_MARKERS)


def is_rate_limit_error(e):
    if is_quota_exhausted_error(e):
        return False
    s = str(e).lower()
    if any(m in s for m in RATE_LIMIT_MARKERS):
        return True
    return "openai" in s and " 429" in s


def is_transient_openai_error(e):
    """Quota, rate limit, 5xx, or network: do not burn slot/writer attempts."""
    if is_quota_exhausted_error(e) or is_rate_limit_error(e):
        return True
    s = str(e).lower()
    if "openai" not in s:
        return False
    return any(tok in s for tok in (" 500", " 502", " 503", " network:", "timed out", "timeout"))


def blocked_until(now=None):
    st = load()
    until = _parse(st.get("until"))
    if until is None:
        return None
    if _now(now) >= until:
        return None
    return until


def is_blocked(now=None):
    return blocked_until(now) is not None


def snapshot(now=None):
    st = load()
    until = blocked_until(now)
    return {
        "blocked": until is not None,
        "until": until.isoformat(timespec="seconds") if until else None,
        "failures": int(st.get("failures") or 0),
        "tripped_at": st.get("tripped_at"),
        "last_error": st.get("last_error"),
        "last_success_at": st.get("last_success_at"),
        "backoff_hours": backoff_hours(),
    }


def ensure_allowed(now=None):
    until = blocked_until(now)
    if until is None:
        return
    raise QuotaBlocked(
        f"openai quota backoff active until {until.isoformat(timespec='seconds')} "
        f"(insufficient_quota / credit_balance_exhausted cooldown)"
    )


def trip(error, now=None):
    """Record a quota exhaustion and start/extend the global cooldown."""
    now = _now(now)
    with _lock:
        st = load()
        current_until = _parse(st.get("until"))
        if current_until and now < current_until:
            # Already cooling down: keep the existing window, refresh the error text.
            st["last_error"] = str(error)[:300]
            save(st)
            return st
        failures = int(st.get("failures") or 0) + 1
        hours = backoff_hours()
        delay_h = hours[min(failures, len(hours)) - 1]
        until = now + timedelta(hours=delay_h)
        st = {
            "failures": failures,
            "until": until.isoformat(timespec="seconds"),
            "tripped_at": now.isoformat(timespec="seconds"),
            "last_error": str(error)[:300],
            "last_success_at": st.get("last_success_at"),
        }
        save(st)
        print(f"[quota] OpenAI quota exhausted; global backoff {delay_h}h until {st['until']} "
              f"(failure #{failures})", flush=True)
        return st


def reset(now=None, reason="success"):
    now = _now(now)
    with _lock:
        prev = load()
        st = _empty()
        st["last_success_at"] = now.isoformat(timespec="seconds")
        if prev.get("failures") or prev.get("until"):
            print(f"[quota] backoff reset ({reason})", flush=True)
        save(st)
        return st


def note_success(now=None):
    st = load()
    if st.get("failures") or st.get("until") or st.get("last_error"):
        reset(now, reason="openai call succeeded")
    elif not st.get("last_success_at"):
        reset(now, reason="openai call succeeded")
