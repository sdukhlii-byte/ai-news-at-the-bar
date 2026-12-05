"""OpenAI calls (stdlib). Key only from config; errors are redacted."""
import base64, json, time, urllib.request, urllib.error
from . import config

def _post(path, body, timeout=300, retries=2):
    for attempt in range(retries + 1):
        req = urllib.request.Request("https://api.openai.com/v1/" + path, data=json.dumps(body).encode(),
                                     headers={"Authorization": "Bearer " + config.OPENAI_API_KEY, "Content-Type": "application/json"})
        try:
            return json.load(urllib.request.urlopen(req, timeout=timeout))
        except urllib.error.HTTPError as e:
            msg = e.read().decode("utf-8", "replace").replace(config.OPENAI_API_KEY, "***")[:300]
            if e.code in (429, 500, 502, 503) and attempt < retries: time.sleep(5 * (attempt + 1)); continue
            raise RuntimeError(f"openai {path} {e.code}: {msg}")
        except (urllib.error.URLError, TimeoutError) as e:
            if attempt < retries: time.sleep(5); continue
            raise RuntimeError(f"openai {path} network: {e}")

def chat_json(model, system, user, images=None):
    content = [{"type": "text", "text": user}]
    for b64 in images or []:
        content.append({"type": "image_url", "image_url": {"url": "data:image/png;base64," + b64}})
    r = _post("chat/completions", {"model": model, "response_format": {"type": "json_object"},
                                   "messages": [{"role": "system", "content": system}, {"role": "user", "content": content if images else user}]})
    return json.loads(r["choices"][0]["message"]["content"])

def image(prompt, out_path):
    r = _post("images/generations", {"model": config.IMAGE_MODEL, "prompt": prompt, "size": "1024x1024",
                                     "quality": config.IMAGE_QUALITY, "n": 1})
    data = base64.b64decode(r["data"][0]["b64_json"])
    open(out_path, "wb").write(data)
    return base64.b64encode(data).decode()
