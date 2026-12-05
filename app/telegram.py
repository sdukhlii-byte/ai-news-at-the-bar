"""Minimal Bot API client (stdlib). The token never appears in logs or errors."""
import json, urllib.request, urllib.error, uuid
from . import config

def _redact(s): return s.replace(config.TELEGRAM_BOT_TOKEN, "***") if config.TELEGRAM_BOT_TOKEN else s

def call(method, fields=None, files=None, timeout=60):
    url = f"https://api.telegram.org/bot{config.TELEGRAM_BOT_TOKEN}/{method}"
    if files:
        b = uuid.uuid4().hex; body = b""
        for k, v in (fields or {}).items():
            v = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
            body += f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
        for k, (fn, data, ct) in files.items():
            body += f'--{b}\r\nContent-Disposition: form-data; name="{k}"; filename="{fn}"\r\nContent-Type: {ct}\r\n\r\n'.encode() + data + b"\r\n"
        body += f"--{b}--\r\n".encode()
        req = urllib.request.Request(url, data=body, headers={"Content-Type": f"multipart/form-data; boundary={b}"})
    else:
        req = urllib.request.Request(url, data=json.dumps(fields or {}).encode(), headers={"Content-Type": "application/json"})
    try:
        r = json.load(urllib.request.urlopen(req, timeout=timeout))
    except urllib.error.HTTPError as e:
        r = json.loads(_redact(e.read().decode("utf-8", "replace")) or "{}")
    if not r.get("ok"):
        raise RuntimeError(f"telegram {method} failed: {_redact(json.dumps(r, ensure_ascii=False))[:300]}")
    return r["result"]

def send(payload):
    """payload = {"method": "sendMessage"|"sendPhoto", "params": {...}, "photo_path": optional}"""
    m, params = payload["method"], dict(payload["params"])
    if m == "sendPhoto":
        data = open(payload["photo_path"], "rb").read()
        return call(m, params, files={"photo": ("cover.png", data, "image/png")})
    return call(m, params)
