"""Digest markdown (the same structure as Добби's issues, so parse_digest keeps working) and blog posts."""
import re
from datetime import datetime

WD = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"]
MON = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября", "октября", "ноября", "декабря"]
TYPES = ["Статья/релиз", "Сигнал тренда", "Product Hunt", "Деньги/кейс", "Видео/подкаст"]

def header(day, issue_no):
    return f"🧠 AI-дайджест · {WD[day.weekday()]}, {day.day} {MON[day.month - 1]} {day.year} · выпуск №{issue_no}"

def _one(s):
    return re.sub(r"\s*\n+\s*", " ", (s or "").strip())

def digest_md(day, issue_no, items, try_today, trends_week=""):
    out = [header(day, issue_no), ""]
    for n, it in enumerate(items, 1):
        typ = it["type"] if it.get("type") in TYPES else "Статья/релиз"
        out.append(f"**{n}. {typ}: {_one(it['title'])}**")
        out.append("Источник: " + " · ".join(f"[{_one(s['label'])}]({s['url']})" for s in it["sources"]))
        out.append(_one(it.get("summary")))
        out.append("Почему важно: " + _one(it.get("why")))
        out.append("Как применить: " + _one(it.get("how")))
        out.append("⏱ " + _one(it.get("read_time") or "5 минут"))
        out.append("")
    if try_today:
        out.append("**Попробовать сегодня:** " + _one(try_today))
        out.append("")
    if trends_week:
        out.append("**Тренды недели:**")
        out.append(trends_week.strip())
        out.append("")
    return "\n".join(out).rstrip() + "\n"

LINK = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")

def _strip_links(s):
    return LINK.sub(lambda m: m.group(1), s)

def excerpt_of(text, n=220):
    t = _strip_links(text).replace("**", "").strip()
    m = re.match(r"(.{60,%d}?[.!?])\s" % n, t + " ")
    if m: return m.group(1)
    return t[:n].rsplit(" ", 1)[0] + "…"

def cap(x):
    return x[:1].upper() + x[1:] if x else x

def digest_posts(day, items, try_today, lead, published_at):
    """Same fields parse_digest.py produced from the md file (position = item number, «Попробовать сегодня» = 99)."""
    posts = []
    for n, it in enumerate(items, 1):
        summ = _one(it.get("summary"))
        posts.append(dict(date=day.isoformat(), kind="digest", type=it["type"] if it.get("type") in TYPES else "Статья/релиз",
                          title=cap(_one(it["title"])), excerpt=excerpt_of(summ), summary=summ,
                          why_important=cap(_one(it.get("why"))), how_to_apply=cap(_one(it.get("how"))),
                          read_time=_one(it.get("read_time")), sources=[{"label": _one(s["label"]), "url": s["url"]} for s in it["sources"]],
                          position=n, is_lead=(n == lead), published_at=published_at))
    if try_today:
        body = cap(_one(try_today))
        posts.append(dict(date=day.isoformat(), kind="digest", type="Попробовать сегодня",
                          title="Попробовать сегодня: " + excerpt_of(body, 90).rstrip(".…"), excerpt=excerpt_of(body),
                          summary=body, why_important="", how_to_apply=body, read_time="~30 минут практики",
                          sources=[], position=99, is_lead=False, published_at=published_at))
    return posts

def sheet_rows(day, items, try_today):
    rows = []
    for it in items:
        rows.append([day.isoformat(), it["type"], _one(it["title"]), "\n".join(s["url"] for s in it["sources"]),
                     _one(it.get("summary")), _one(it.get("why")), _one(it.get("how")), _one(it.get("read_time"))])
    if try_today:
        rows.append([day.isoformat(), "Попробовать сегодня", "Попробовать сегодня", "", _one(try_today), "", "", "~30 минут"])
    return rows
