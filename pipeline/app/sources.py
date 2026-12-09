"""Candidate news without X: RSS/Atom of labs and authors, Hacker News (Algolia API), Product Hunt Atom feed, arXiv (keyword-filtered)."""
import html, json, re, urllib.request, urllib.parse
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from concurrent.futures import ThreadPoolExecutor
from . import db

UA = {"User-Agent": "Mozilla/5.0 (compatible; ai-potok-pipeline/1.0; personal digest)"}

FEEDS = [
    ("Simon Willison", "https://simonwillison.net/atom/everything/"),
    ("Latent Space", "https://www.latent.space/feed"),
    ("Interconnects", "https://www.interconnects.ai/feed"),
    ("Ben's Bites", "https://www.bensbites.com/feed"),
    ("Sebastian Raschka", "https://magazine.sebastianraschka.com/feed"),
    ("OpenAI", "https://openai.com/news/rss.xml"),
    ("Hugging Face", "https://huggingface.co/blog/feed.xml"),
    ("Google AI", "https://blog.google/technology/ai/rss/"),
    ("Google DeepMind", "https://deepmind.google/blog/rss.xml"),
    ("MIT Technology Review", "https://www.technologyreview.com/topic/artificial-intelligence/feed"),
    ("TechCrunch AI", "https://techcrunch.com/category/artificial-intelligence/feed/"),
    ("Y Combinator", "https://www.ycombinator.com/blog/rss"),
    ("Addy Osmani", "https://addyosmani.com/rss.xml"),
]
PH_FEED = "https://www.producthunt.com/feed"
ARXIV = ["https://export.arxiv.org/rss/cs.AI", "https://export.arxiv.org/rss/cs.CL"]
ARXIV_KW = re.compile(r"\bagent|agentic|tool use|benchmark|inference cost|small model|open[- ]weight|reasoning model|code generation|video generation|image generation|\bRAG\b|retrieval", re.I)
AI_KW = re.compile(r"\bAI\b|\bA\.I\.|LLM|GPT|Claude|Gemini|Grok|OpenAI|Anthropic|DeepMind|Mistral|DeepSeek|Qwen|Llama|agent|\bmodels?\b|neural|machine learning|\bML\b|diffusion|Copilot|Cursor|chatbot|inference|transformer|token|prompt|\bMCP\b|vibe", re.I)
GENERAL = ("MIT Technology Review", "TechCrunch AI", "Y Combinator", "Hacker News")

def get(url, timeout=25, max_bytes=3_000_000):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read(max_bytes).decode("utf-8", "replace")

def _dt(s):
    s = (s or "").strip()
    if not s: return None
    try: d = parsedate_to_datetime(s)
    except Exception:
        try: d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except Exception: return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)

def clean(s, n=None):
    s = html.unescape(re.sub(r"<[^>]+>", " ", html.unescape(s or "")))
    s = re.sub(r"\s+", " ", s).strip()
    return s[:n] if n else s

def parse_feed(xml, source):
    out = []
    for _, it in re.findall(r"<(item|entry)[\s>](.*?)</\1>", xml, re.S):
        t = re.search(r"<title[^>]*>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</title>", it, re.S)
        link = (re.search(r'<link[^>]*rel="alternate"[^>]*href="([^"]+)"', it) or re.search(r'<link[^>]*href="([^"]+)"', it)
                or re.search(r"<link>(?:<!\[CDATA\[)?\s*(.*?)\s*(?:\]\]>)?</link>", it, re.S))
        d = re.search(r"<(pubDate|published|updated|dc:date)>(.*?)</\1>", it, re.S)
        body = re.search(r"<(description|summary|content)[^>]*>(.*?)</\1>", it, re.S)
        if not (t and link): continue
        url = html.unescape(link.group(1).strip())
        if "producthunt.com" in url: url = url.split("?")[0]
        out.append({"source": source, "title": clean(t.group(1)), "url": url,
                    "date": _dt(d.group(2)) if d else None, "snippet": clean(body.group(2) if body else "", 300)})
    return out

def _feed(name_url):
    name, url = name_url
    try: return parse_feed(get(url), name)
    except Exception as e:
        print(f"[sources] {name}: {type(e).__name__} {str(e)[:80]}"); return []

def hn(since):
    out, seen = [], set()
    try:
        ts = int(since.timestamp())
        hits = json.loads(get("https://hn.algolia.com/api/v1/search?tags=front_page&hitsPerPage=60")).get("hits", [])
        hits += json.loads(get(f"https://hn.algolia.com/api/v1/search_by_date?tags=story&hitsPerPage=80&numericFilters=points>60,created_at_i>{ts}")).get("hits", [])
    except Exception as e:
        print(f"[sources] HN: {type(e).__name__} {str(e)[:80]}"); return out
    for h in hits:
        if h["objectID"] in seen: continue
        seen.add(h["objectID"])
        title = h.get("title") or ""
        if not AI_KW.search(title): continue
        hn_url = f"https://news.ycombinator.com/item?id={h['objectID']}"
        out.append({"source": "Hacker News", "title": title, "url": h.get("url") or hn_url, "hn_url": hn_url,
                    "points": h.get("points"), "comments": h.get("num_comments"),
                    "date": datetime.fromtimestamp(h.get("created_at_i", 0), timezone.utc), "snippet": ""})
    return out

def arxiv():
    out = []
    for u in ARXIV:
        for i in _feed(("arXiv", u)):
            if ARXIV_KW.search(i["title"] + " " + i["snippet"]): out.append(i)
    return out[:20]

def collect(since, include_arxiv=True):
    """Fresh, never-published candidates since a tz-aware datetime."""
    with ThreadPoolExecutor(8) as ex:
        feeds = [x for lst in ex.map(_feed, FEEDS + [("Product Hunt", PH_FEED)]) for x in lst]
    cands = feeds + hn(since) + (arxiv() if include_arxiv else [])
    fresh, seen = [], set()
    for c in cands:
        if c["source"] != "arXiv":
            if not c["date"] or c["date"] < since: continue
        if c["source"] in GENERAL[:3] and not AI_KW.search(c["title"] + " " + c["snippet"]): continue
        n = db.norm_url(c["url"])
        if n in seen or db.is_seen(c["url"]) or (c.get("hn_url") and db.is_seen(c["hn_url"])): continue
        seen.add(n); fresh.append(c)
    for i, c in enumerate(fresh):
        c["id"] = f"c{i}"
        c["date"] = c["date"].isoformat(timespec="minutes") if c["date"] else ""
    return fresh

def page_text(url, limit=7000):
    """Readable text of a source page, for writing and fact-checking. Failures return ''."""
    try:
        s = get(url, timeout=25)
    except Exception:
        return ""
    s = re.sub(r"<(script|style|nav|header|footer|noscript|svg|form)[^>]*>.*?</\1>", " ", s, flags=re.S | re.I)
    m = re.search(r"<(article|main)[^>]*>(.*?)</\1>", s, re.S | re.I)
    return clean(m.group(2) if m and len(m.group(2)) > 2000 else s)[:limit]

def hn_discussion(hn_url, limit=2500):
    try:
        oid = urllib.parse.parse_qs(urllib.parse.urlsplit(hn_url).query)["id"][0]
        d = json.loads(get(f"https://hn.algolia.com/api/v1/items/{oid}"))
        kids = d.get("children") or []
        parts = [f"[Hacker News: {d.get('points')} points, {len(kids)} top-level comments]"]
        for ch in kids[:12]:
            if ch.get("text"): parts.append("- " + clean(ch["text"], 300))
        return " ".join(parts)[:limit]
    except Exception:
        return ""
