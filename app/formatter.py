"""Mini-markdown (**bold**, '> ' quote, [text](url)) -> Telegram HTML, plus pre-send validation."""
import html, re, difflib

TG_CAPTION_LIMIT = 1024
TG_MESSAGE_LIMIT = 4096
SOFT_PHOTO = 950
SOFT_MESSAGE = 1900

def hard_limit(fmt):
    return TG_CAPTION_LIMIT if fmt == "photo" else TG_MESSAGE_LIMIT

def soft_limit(fmt):
    return SOFT_PHOTO if fmt == "photo" else SOFT_MESSAGE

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

def _paras(markup):
    return [p.strip() for p in re.split(r"\n\s*\n", markup.strip()) if p.strip()]

def _pack(parts):
    return "\n\n".join(parts)

def _fits(parts, max_vis):
    text = _pack(parts)
    h = to_tg_html(text)
    return (visible_len(h) <= max_vis and tags_balanced(h)), text, h

def _trim_words(block, keep_min=1):
    words = block.split()
    if len(words) <= keep_min:
        return []
    out = []
    for n in range(len(words) - 1, keep_min - 1, -1):
        chunk = " ".join(words[:n]).rstrip(" ,;:")
        if chunk:
            out.append(chunk)
    return out

def trim_markup(markup, max_vis):
    """Drop body paragraphs from the end, then shorten leftover text, keeping the headline and a verdict ending."""
    parts = _paras(markup)
    if not parts:
        h = to_tg_html(markup)
        return markup, h
    ok, text, h = _fits(parts, max_vis)
    if ok:
        return text, h
    head, end = parts[0], (parts[-1] if len(parts) > 1 else None)
    body = parts[1:-1] if len(parts) > 2 else []
    while True:
        cand = [head] + body + ([end] if end else [])
        ok, text, h = _fits(cand, max_vis)
        if ok:
            return text, h
        if body:
            body.pop()
            continue
        break
    if end:
        for shortened in _trim_words(end, keep_min=2):
            ok, text, h = _fits([head, shortened], max_vis)
            if ok:
                return text, h
    for shortened in _trim_words(head, keep_min=2):
        cand = [shortened] + ([end] if end else [])
        ok, text, h = _fits(cand, max_vis)
        if ok:
            return text, h
    # last resort: hard-cut visible characters on a packed headline (+ ending if it still fits)
    plain_head = head
    for n in range(len(plain_head), 8, -1):
        cand = [plain_head[:n].rstrip() + "…"]
        ok, text, h = _fits(cand, max_vis)
        if ok:
            return text, h
    return text, h

BAR_RU = re.compile(r"\bбар(?:а|е|у|ом|ы|ов|ах)?\b|бармен|барн(?:ый|ая|ое|ой|ую|ые|ых|ого|ому|ым|ыми|ой)\b|барист|стойк|табурет|налей|налил|нальём|наливает|посошок|рюмк|бокал|за счёт заведения|за счет заведения|кабак|паб\b", re.I)
BAR_EN = re.compile(r"\bbars?\b|bartend|barkeep|barstool|\bstools?\b|\bpubs?\b|tavern|last call|nightcap|\bon the house\b|\bcheers\b|\bpour(?:s|ed|ing)?\b|\bpint\b|\bbar tab\b|\bcounter\b", re.I)

def bar_words(lang, text):
    """Bar/bartender/counter imagery is banned everywhere in text and covers (the concept lives only in name + avatar)."""
    rx = BAR_RU if lang == "ru" else BAR_EN
    return sorted({m.group(0).lower() for m in rx.finditer(re.sub(r"\s+", " ", text))})

def cover_errors(lang, cover, headline=""):
    errs = []
    txt, st = (cover.get("text") or "").strip(), (cover.get("sticker") or "").strip()
    if len(txt.split()) > 5: errs.append(f"cover text too long ({len(txt.split())} words, max 5)")
    if len(st.split()) > 6: errs.append(f"cover sticker too long ({len(st.split())} words, max 6)")
    if len((txt + " " + st).split()) > 11: errs.append("cover has more than 11 words in total")
    bad = bar_words(lang, " ".join([txt, st])) + bar_words("en", cover.get("scene", ""))
    if bad: errs.append("bar imagery on the cover: " + ", ".join(bad))
    if txt and headline:
        a = set(re.findall(r"\w+", txt.lower())); b = set(re.findall(r"\w+", headline.lower()))
        if len(a) >= 3 and len(a & b) / len(a) > 0.6: errs.append("cover text restates the post headline: make it a punchline, a fake quote or a euphemism in quotes")
    if not cover.get("scene"): errs.append("cover has no scene")
    return errs

def length_feedback(fmt, vis):
    soft, hard = soft_limit(fmt), hard_limit(fmt)
    if fmt == "photo":
        return (f"Too long: {vis} visible characters. Shorten to at most {soft} (Telegram caption hard cap is {hard}). "
                "Cut body paragraphs; keep the bold headline and the one-line verdict ending. Do not add new facts.")
    return (f"Too long: {vis} visible characters. Shorten to at most {soft} (channel target 1100-{soft}; Telegram hard cap is {hard}). "
            "Cut body paragraphs; keep the bold headline and the one-line verdict ending. Do not add new facts.")

def validate(lang, markup, html_text, fmt, used, banned, max_subheads=3):
    """Returns a list of problems; empty list = OK. Hard length limits are Telegram's: caption 1024, message 4096."""
    errs = []
    vis = visible_len(html_text)
    cap = hard_limit(fmt)
    if vis > cap:
        kind = "caption" if fmt == "photo" else "message"
        errs.append(f"{kind} too long: {vis} > {cap}")
    if not tags_balanced(html_text): errs.append("unbalanced tags")
    first = markup.strip().split("\n")[0] if markup.strip() else ""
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
    bw = bar_words(lang, re.sub(r"<[^>]+>", " ", html_text))
    if bw: errs.append("bar imagery is banned in posts: " + ", ".join(bw) + " (rewrite without any bar/counter/stool/drink-pouring wording)")
    if lang == "ru":
        plain = re.sub(r"<[^>]+>", " ", html_text)
        runs = re.findall(r"\b[A-Za-z][A-Za-z'-]+(?:\s+[a-z][A-Za-z'-]+){1,}", plain)
        if runs: errs.append("untranslated English phrases: " + "; ".join(runs[:4]))
    recent = used[-15:]
    last_line = [l for l in markup.strip().split("\n") if l.strip()][-1] if markup.strip() else ""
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
    return {"post": post_id, "headline": lines[0].strip("*") if lines else "", "subheadings": subs,
            "first": (body[0][:90] + "…") if body else "", "last": lines[-1] if lines else "",
            "emoji": sorted(set(emojis)), "skeleton": spec.get("skeleton", "")}
