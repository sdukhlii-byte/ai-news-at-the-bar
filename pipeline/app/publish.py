"""Outputs: blog ingest, Telegram DM to Stan, Google Sheet rows. Every one refuses to act unless PUBLISHING_ENABLED=true."""
import base64, html, json, re, time, urllib.request, urllib.error, urllib.parse
from . import config

class Disabled(RuntimeError):
    pass

def _guard():
    if not config.PUBLISHING_ENABLED:
        raise Disabled("PUBLISHING_ENABLED=false")

def _req(url, data=None, headers=None, method=None, timeout=60):
    body = json.dumps(data, ensure_ascii=False).encode() if data is not None and not isinstance(data, bytes) else data
    h = {"Content-Type": "application/json"} if data is not None else {}
    h.update(headers or {})
    req = urllib.request.Request(url, data=body, headers=h, method=method or ("POST" if data is not None else "GET"))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, {"error": config.redact(e.read().decode("utf-8", "replace"))[:300]}

# ---------- blog ----------
def ingest(posts, tries=2):
    _guard()
    if not config.INGEST_KEY: raise RuntimeError("INGEST_KEY is not set")
    last = None
    for i in range(tries):
        try:
            code, out = _req(config.INGEST_URL, {"posts": posts}, {"x-ingest-key": config.INGEST_KEY})
            if code == 200 and out.get("ok"): return out
            last = f"ingest {code}: {out}"
        except Exception as e:
            last = f"ingest {type(e).__name__}: {config.redact(e)[:200]}"
        time.sleep(5)
    raise RuntimeError(last)

# ---------- Telegram ----------
LINK = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")

def md_to_tg_html(md):
    out = []
    for line in md.split("\n"):
        parts, pos = [], 0
        for m in LINK.finditer(line):
            parts.append(html.escape(line[pos:m.start()], quote=False))
            parts.append(f'<a href="{html.escape(m.group(2))}">{html.escape(m.group(1), quote=False)}</a>')
            pos = m.end()
        parts.append(html.escape(line[pos:], quote=False))
        s = "".join(parts)
        s = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s)
        out.append(s)
    return "\n".join(out)

def chunks(md, limit=3500):
    """Split an issue at item boundaries so every Telegram message stays under the 4096 limit."""
    blocks, cur = re.split(r"\n(?=\*\*)", md), ""
    out = []
    for b in blocks:
        if len(cur) + len(b) + 1 > limit and cur:
            out.append(cur); cur = ""
        while len(b) > limit:
            cut = b.rfind("\n", 0, limit)
            cut = cut if cut > 500 else limit
            out.append(b[:cut]); b = b[cut:]
        cur = (cur + "\n" + b) if cur else b
    if cur: out.append(cur)
    return out

def tg_send(text_html, reply_to=None):
    _guard()
    if not config.TELEGRAM_ENABLED: raise Disabled("TELEGRAM_ENABLED=false")
    if not (config.TELEGRAM_BOT_TOKEN and config.STAN_CHAT_ID): raise RuntimeError("Telegram DM not configured")
    data = {"chat_id": config.STAN_CHAT_ID, "text": text_html, "parse_mode": "HTML",
            "link_preview_options": {"is_disabled": True}}
    if reply_to: data["reply_parameters"] = {"message_id": reply_to, "allow_sending_without_reply": True}
    code, out = _req(f"https://api.telegram.org/bot{config.TELEGRAM_BOT_TOKEN}/sendMessage", data)
    if code != 200 or not out.get("ok"):
        raise RuntimeError(f"telegram {code}: {config.redact(out)[:200]}")
    return out["result"]["message_id"]

def notify(text):
    """Plain alert to Stan. Never raises; only logged when publishing or Telegram is disabled."""
    try:
        return tg_send(html.escape(text, quote=False))
    except Disabled as e:
        print(f"[notify, not sent: {e}] {text}")
    except Exception as e:
        print(f"[notify failed] {config.redact(e)[:200]}")

# ---------- Google Sheets (service account) ----------
def sheets_enabled():
    return bool(config.GOOGLE_SA_JSON.strip())

def _b64(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()

def _sa_token():
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding
    sa = json.loads(config.GOOGLE_SA_JSON)
    now = int(time.time())
    head = _b64(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
    claim = _b64(json.dumps({"iss": sa["client_email"], "scope": "https://www.googleapis.com/auth/spreadsheets",
                             "aud": "https://oauth2.googleapis.com/token", "iat": now, "exp": now + 3600}).encode())
    key = serialization.load_pem_private_key(sa["private_key"].encode(), password=None)
    sig = _b64(key.sign(f"{head}.{claim}".encode(), padding.PKCS1v15(), hashes.SHA256()))
    body = urllib.parse.urlencode({"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                                   "assertion": f"{head}.{claim}.{sig}"}).encode()
    req = urllib.request.Request("https://oauth2.googleapis.com/token", data=body,
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())["access_token"]

def sheet_rows(rows):
    """Insert rows at the top of the tab (under the header), newest first. Columns A..I, I = unchecked checkbox."""
    _guard()
    if not sheets_enabled(): raise Disabled("GOOGLE_SA_JSON not set")
    tok = _sa_token()
    h = {"Authorization": "Bearer " + tok}
    base = f"https://sheets.googleapis.com/v4/spreadsheets/{config.SHEET_ID}"
    n = len(rows)
    code, out = _req(base + ":batchUpdate", {"requests": [{"insertDimension": {
        "range": {"sheetId": config.SHEET_TAB_ID, "dimension": "ROWS", "startIndex": 1, "endIndex": 1 + n},
        "inheritFromBefore": False}}]}, h)
    if code != 200: raise RuntimeError(f"sheets insert {code}: {out}")
    rng = urllib.parse.quote(f"'{config.SHEET_TAB}'!A2:I{n + 1}")
    code, out = _req(f"{base}/values/{rng}?valueInputOption=USER_ENTERED",
                     {"range": f"'{config.SHEET_TAB}'!A2:I{n + 1}", "values": [r[:8] + [False] for r in rows]}, h, method="PUT")
    if code != 200: raise RuntimeError(f"sheets write {code}: {out}")
    return n
