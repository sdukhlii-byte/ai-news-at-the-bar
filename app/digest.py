"""News source: AI Potok daily digest. Public site first; optional local YYYY-MM-DD.md folder."""
import html, re, urllib.request
from . import config

UA = {"User-Agent": "Mozilla/5.0 (compatible; ai-bar-autoposter/1.0)"}

def _get(url, timeout=25):
    return urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout).read().decode("utf-8", "replace")

def _text(s):
    s = re.sub(r"<(script|style|nav|header|footer)[^>]*>.*?</\1>", "", s, flags=re.S)
    t = html.unescape(re.sub(r"<[^>]+>", "\n", s))
    return re.sub(r"\n\s*\n+", "\n", t).strip()

def list_items(limit=25):
    """Newest-first list of {id,url} from the digest home page."""
    home = _get(config.DIGEST_SITE)
    ids = []
    for m in re.finditer(r"/post/([0-9a-f-]{36})", home):
        if m.group(1) not in ids: ids.append(m.group(1))
    return [{"id": i, "url": f"{config.DIGEST_SITE}/post/{i}"} for i in ids[:limit]]

def load_item(it):
    page = _get(it["url"])
    title = html.unescape(re.sub(r"\s*—\s*AI Поток\s*$", "", (re.search(r"<title>(.*?)</title>", page, re.S) or [0, ""])[1])).strip()
    desc = html.unescape((re.search(r'<meta name="description" content="(.*?)"\s*/?>', page, re.S) or [0, ""])[1]).strip()
    body = _text(page)
    why = ""
    m = re.search(r"Почему важно\n(.+?)\n(?:Источники|Как применить)", body, re.S)
    if m: why = m.group(1).strip()
    srcs = []
    for m in re.finditer(r'<a [^>]*href="(https?://[^"]+)"', page):
        u = html.unescape(m.group(1))
        if config.DIGEST_SITE.split("//")[1] not in u and u not in srcs and "lovable" not in u: srcs.append(u)
    return {**it, "title": title, "summary": desc, "why": why, "sources": srcs[:4]}

def fetch_source_text(url, limit=9000):
    """Primary source text for fact-grounding; failures are non-fatal."""
    try: return _text(_get(url))[:limit]
    except Exception as e: return ""

BAD_TOPICS = re.compile(r"casino|казино|betting|ставк[аи]|гэмблинг|gambl|sweepstake|порн|nsfw", re.I)

def pick(used_ids, avoid_ids=(), skip_ids=()):
    """Newest item not used by this channel, preferring ones the sibling channel hasn't used. Skips off-limits topics and skip_ids (e.g. items that failed fact-check this slot)."""
    used_ids, avoid_ids, skip_ids = set(used_ids or []), set(avoid_ids or []), set(skip_ids or [])
    items = list_items()
    ordered = [i for i in items if i["id"] not in used_ids and i["id"] not in skip_ids and i["id"] not in avoid_ids] + \
              [i for i in items if i["id"] not in used_ids and i["id"] not in skip_ids and i["id"] in avoid_ids]
    for it in ordered:
        item = load_item(it)
        if BAD_TOPICS.search(item["title"] + " " + item["summary"]): continue
        item["source_texts"] = [(u, fetch_source_text(u)) for u in item["sources"][:2]]
        return item
    return None

def pick_by_id(item_id):
    """Load a specific digest item (used for samples/dry-runs of an already known news item)."""
    it = {"id": item_id, "url": f"{config.DIGEST_SITE}/post/{item_id}"}
    item = load_item(it)
    item["source_texts"] = [(u, fetch_source_text(u)) for u in item["sources"][:2]]
    return item
