"""Mini-markdown (**bold**, '> ' quote, [text](url)) -> Telegram HTML, plus pre-send validation."""
import html, re, difflib

def to_tg_html(text):
    def inline(s):
        s = html.escape(s, quote=False)
        s = re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", lambda m: f'<a href="{m.group(2)}">{m.group(1)}</a>', s)
        return re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s)
    out, lines, i = [], text.strip().split("\n"), 0
    while i < len(lines):
        if lines[i].startswith("> "):
            q = []
            while i < len(lines) and lines[i].startswith("> "):
                q.append(inline(lines[i][2:])); i += 1
            out.append("<blockquote>" + "\n".join(q) + "</blockquote>")
        else:
            out.append(inline(lines[i])); i += 1
    return "\n".join(out)

def visible_len(h): return len(html.unescape(re.sub(r"<[^>]+>", "", h)))

def _sim(a, b): return difflib.SequenceMatcher(None, a.lower(), b.lower()).ratio()

def tags_balanced(h):
    stack = []
    for m in re.finditer(r"<(/?)(b|i|u|s|a|code|pre|blockquote|tg-spoiler)(?:\s[^>]*)?>", h):
        close, tag = m.group(1), m.group(2)
        if not close: stack.append(tag)
        else:
            if not stack or stack.pop() != tag: return False
    return not stack

def validate(lang, markup, html_text, fmt, used, banned, max_subheads=3):
    """Returns a list of problems; empty list = OK. fmt is 'photo' (caption <=1024) or 'message' (<=4096)."""
    errs = []
    vis = visible_len(html_text)
    if fmt == "photo" and vis > 1024: errs.append(f"caption too long: {vis} > 1024")
    if fmt == "message" and vis > 4096: errs.append(f"message too long: {vis} > 4096")
    if not tags_balanced(html_text): errs.append("unbalanced tags")
    first = markup.strip().split("\n")[0]
    if not (first.startswith("**") and first.endswith("**")): errs.append("first line is not bold")
    if first.rstrip("*").endswith("."): errs.append("headline ends with a period")
    subs = [l[2:-2] for l in markup.split("\n")[1:] if l.startswith("**") and l.endswith("**") and l.count("**") == 2]
    if len(subs) > max_subheads: errs.append(f"too many subheadings ({len(subs)})")
    nq = len(re.findall(r"<blockquote>", html_text))
    if nq > 3: errs.append("too many quotes")
    if re.search(r"(?<!\w)#\w+", re.sub(r"<[^>]+>", "", html_text)): errs.append("hashtag found")
    if re.search(r"подпиш|subscribe|follow us|share this", markup, re.I): errs.append("CTA found")
    low = markup.lower()
    for ph in banned:
        if ph.lower() in low: errs.append(f"banned phrase: {ph}")
    if lang == "ru":
        plain = re.sub(r"<[^>]+>", " ", html_text)
        runs = re.findall(r"\b[A-Za-z][A-Za-z'-]+(?:\s+[a-z][A-Za-z'-]+){1,}", plain)   # 'average profit', 'total revenue'
        if runs: errs.append("untranslated English phrases: " + "; ".join(runs[:4]))
    # anti-repeat vs the last 15 journal entries
    recent = used[-15:]
    last_line = [l for l in markup.strip().split("\n") if l.strip()][-1]
    for u in recent:
        for s in subs:
            if any(_sim(s, o) > 0.8 for o in u.get("subheadings", [])): errs.append(f"subheading repeats journal: {s}")
        if u.get("last") and _sim(last_line, u["last"]) > 0.75: errs.append("ending repeats journal")
        if u.get("headline") and _sim(first.strip("*"), u["headline"]) > 0.8: errs.append("headline repeats journal")
    return errs

def journal_entry(post_id, markup, spec):
    lines = [l for l in markup.strip().split("\n") if l.strip()]
    subs = [l[2:-2] for l in lines[1:] if l.startswith("**") and l.endswith("**") and l.count("**") == 2]
    body = [l for l in lines[1:] if not l.startswith("**") and not l.startswith("> ")]
    emojis = re.findall(r"[\U0001F300-\U0001FAFF\u2600-\u27BF\u23F1-\u23F3]\uFE0F?", markup)
    return {"post": post_id, "headline": lines[0].strip("*"), "subheadings": subs,
            "first": (body[0][:90] + "…") if body else "", "last": lines[-1],
            "emoji": sorted(set(emojis)), "skeleton": spec.get("skeleton", "")}
