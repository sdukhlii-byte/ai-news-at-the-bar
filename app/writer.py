"""Turn a digest item into a post: LLM draft -> validation -> fact check -> retry with feedback."""
import json, random, re
from . import config, llm, formatter, state

def _style(lang):
    md = (config.ROOT / "prompts" / "style-guide.md").read_text(encoding="utf-8")
    parts = re.split(r"(?m)^(?=## \d+\.)", md)
    keep = [p for p in parts if (m := re.match(r"## (\d+)\.", p)) and m.group(1) in config.CHANNELS[lang]["style_sections"]]
    return "".join(keep)

def _banned(lang):
    d = state.phrases(lang)
    return d.get("source_banned_phrases", []) + d.get("banned_crutches", [])

SCHEMA = """Return ONE JSON object:
{
 "markup": "post text in mini-markdown: **bold** for headline/subheadings, '> ' prefix for quote lines, [word](url) for a source link on a word. Headline is the first line, bold, no trailing period.",
 "skeleton": "short label of the structure you used",
 "cover": {"scene": "English, ONE sentence of at most 30 words: ONE main subject (a single character, robot or object) in ONE absurd, specific, instantly readable situation, with at most one prop; photoreal, generic fictional characters only (NO real or look-alike public figures, no logos, nothing bar-related); the picture is the joke and reads in one second, with no crowds, no multi-part machinery, no scenes needing explanation",
           "joke": "English, one line: what exactly is funny in the picture",
           "text": "0-5 words in the post language, sentence case, NOT a restatement of the headline: a fake line in the hero's mouth, a euphemism in quotes, or a one-word label. Empty string if the picture is enough",
           "sticker": "0-6 words in the post language, lowercase, the dry second layer of the joke. Empty string if not needed"},
 "facts": ["every number, name, date, quote used in the post, each as it appears in the SOURCE"]
}"""

def _prompt(lang, item, fmt, used, feedback):
    ch = config.CHANNELS[lang]
    target = ("SHORT format: visible length 600-950 characters, at most 1 subheading, at most 1 quote." if fmt == "photo"
              else "LONG format: visible length 1100-1900 characters, 1-2 subheadings, 1-2 quotes.")
    lang_name = "Russian" if lang == "ru" else "English"
    system = (f"You write posts for a Telegram channel ({ch['handle']}) about AI news, in {lang_name}. The voice is an opinionated insider with takes, not a news desk.\n"
              "Follow the style guide strictly, especially the last section about attitude. NEVER invent facts, numbers, names, quotes or motives: use only the SOURCE (opinions and jokes are allowed, invented facts are not). "
              "Attribute doubtful claims ('per the founder', 'со слов'). No hashtags, no calls to subscribe, no gambling promotion. "
              "ABSOLUTE BAN: no bar, bartender, counter, stool, drinks, pouring, pub or tavern wording or imagery anywhere (text, subheadings, cover). "
              "VOICE: the author has an opinion in EVERY paragraph: one or two sentences of fact, then a reaction (disbelief, mockery, 'and so what'). Commentary is at least 40% of the text. "
              "The headline is already a verdict (a fake line in the hero's mouth, a euphemism in quotes, or the outcome as a punchline), never 'Company X announced Y'. "
              "Use 4-6 different devices: deflate the company's own number, a fake quote clearly framed as such, a euphemism in quotes with its plain translation, mock laziness/honesty, a compliment that stings, an off-topic meme subheading, a one-line caption paragraph, direct address to the reader, a parenthetical eye-roll. "
              "Conversational and slangy as a norm. End with a one-line verdict, no moral, no recap. If the post could be forwarded as a news digest after removing two or three remarks, rewrite it with more attitude. "
              "INVENTED QUOTES: a fake line in a hero's mouth is allowed only if it is obviously a paraphrase/parody and contains no numbers, names or claims that are not in the SOURCE. "
              "COVER: the image is the joke (absurd concrete situation, generic characters or robots). Cover text is optional, at most 5 words plus an optional sticker of at most 6 words, and must not repeat the headline. "
              "Do not draw or describe real people on the cover. "
              "Naturally work in the topic keywords (AI / ИИ, нейросети, ChatGPT, OpenAI etc. when the news is about them) without keyword stuffing. "
              + ("Write ENTIRELY in Russian: translate every English phrase and number label (e.g. 'average profit' -> 'средняя прибыль', 'hours' -> 'часов'); keep only proper names, product names and quoted titles in Latin. A quote block must be translated too. " if lang == "ru" else
                 "Write entirely in English; quote the source's original English wording exactly. ") +
              "\n\n=== STYLE GUIDE ===\n" + _style(lang) + "\n\n" + SCHEMA)
    recent = state.phrases(lang)["used"][-15:]
    src = "\n\n".join(f"[{u}]\n{t}" for u, t in item.get("source_texts", []) if t)
    user = (f"{target}\n\nDIGEST ITEM TITLE: {item['title']}\nDIGEST SUMMARY: {item['summary']}\nWHY IT MATTERS (digest): {item['why']}\n"
            f"SOURCE LINKS: {', '.join(item['sources'])}\n\nSOURCE TEXT (primary):\n{src[:16000]}\n\n"
            f"JOURNAL OF RECENT POSTS (do not reuse any of these headlines/subheadings/endings/emoji-punchlines; use a different subheading form and ending type than the last three):\n"
            f"{json.dumps(recent[-15:], ensure_ascii=False)}\n\nBANNED PHRASES: {json.dumps(_banned(lang), ensure_ascii=False)}\n")
    if feedback: user += "\nYOUR PREVIOUS DRAFT WAS REJECTED. Fix all of these and rewrite:\n- " + "\n- ".join(feedback)
    return system, user

def unsupported_feedback(claim):
    """Tell the writer to drop or rephrase one exact unsourced claim, including cover text. Does not waive the check."""
    return (f"Remove or rephrase this unsupported claim, including if it appears in the headline or the cover text/sticker: «{claim}». "
            "Do not replace it with another fact that is not in the SOURCE. Jokes and opinions are fine; unsourced factual assertions are not.")

def fact_check(item, markup, facts=None, cover=None):
    src = (item["summary"] + "\n" + item["why"] + "\n" + "\n".join(t for _, t in item.get("source_texts", [])))[:20000]
    cover_blob = ""
    if cover:
        cover_blob = (f"\n\nCOVER TEXT: {cover.get('text') or ''}\n"
                      f"COVER STICKER: {cover.get('sticker') or ''}")
    r = llm.chat_json(config.CHECK_MODEL,
        "You are a fact checker. For each CHECKABLE claim in the POST and in COVER TEXT / COVER STICKER "
        "(numbers, amounts, dates, names, titles, quotes, who-did-what, comparative factual assertions) decide whether the SOURCE supports it. "
        "Paraphrase, translation, rounding of wording, jokes, rhetorical framing, the narrator's opinion and obvious summaries are NOT claims; ignore them. "
        'Answer JSON: {"claims": [{"claim": "...", "supported": true|false, "evidence": "short quote from SOURCE or empty"}]}. supported=false only if the SOURCE contradicts it or has nothing about it.',
        f"SOURCE:\n{src}\n\nPOST:\n{markup}{cover_blob}")
    return [c["claim"] for c in r.get("claims", []) if c.get("supported") is False]

def voice_check(lang, markup):
    """LLM judge: reject digest-like, dry posts."""
    r = llm.chat_json(config.CHECK_MODEL,
        "You judge the VOICE of a Telegram post (a sarcastic insider channel, like a friend with strong opinions). "
        "Count paragraphs that carry the author's own reaction/opinion/mockery (not just facts). "
        'Answer JSON: {"paragraphs": n, "opinionated": n, "digest_like": true|false, "problem": "one sentence on what is dry or flat, or empty"}. '
        "digest_like=true if the post reads like a news summary with a joke or two added, or if fewer than about 60% of body paragraphs have visible author attitude.",
        markup)
    return r

class PostRejected(RuntimeError):
    def __init__(self, errors, item_id=None):
        self.errors = list(errors)
        self.item_id = item_id
        super().__init__("post rejected after retries: " + "; ".join(self.errors)[:400])

    def is_fact_check(self):
        return any("unsupported" in e.lower() or "Remove or rephrase this unsupported claim" in e for e in self.errors)

def _only_length(errs):
    return bool(errs) and all("too long" in e.lower() for e in errs)

def write(lang, item, fmt, tries=None):
    tries = config.WRITER_TRIES if tries is None else tries
    used = state.phrases(lang)["used"]; banned = _banned(lang)
    feedback, last = [], None
    max_subheads = 2 if lang == "en" else 3
    tg_fmt = "photo" if fmt == "photo" else "message"
    for attempt in range(tries):
        system, user = _prompt(lang, item, fmt, used, feedback)
        spec = llm.chat_json(config.TEXT_MODEL, system, user)
        markup = spec["markup"].strip()
        h = formatter.to_tg_html(markup)
        errs = formatter.validate(lang, markup, h, tg_fmt, used, banned, max_subheads=max_subheads)
        errs += formatter.cover_errors(lang, spec.get("cover", {}), markup.strip().split("\n")[0].strip("*"))
        vis = formatter.visible_len(h)
        over_soft = vis > formatter.soft_limit(fmt)
        if over_soft:
            # Soft target is feedback to shorten, not a reason to drop the slot.
            if vis > formatter.hard_limit(fmt) or attempt < tries - 1:
                if not any("too long" in e.lower() for e in errs):
                    errs = [formatter.length_feedback(fmt, vis)] + errs
        if not errs:
            v = voice_check(lang, markup)
            if v.get("digest_like"):
                errs.append("voice too dry / digest-like: " + (v.get("problem") or "add the author's reaction to every paragraph"))
        if not errs:
            bad = fact_check(item, markup, spec.get("facts", []), spec.get("cover"))
            errs = [unsupported_feedback(b) for b in bad]
        if not errs:
            return spec, markup, h
        last = spec
        # Last attempt still over the Telegram hard cap: trim instead of rejecting.
        if attempt == tries - 1 and any("too long" in e.lower() for e in errs):
            trimmed, h2 = formatter.trim_markup(markup, formatter.hard_limit(fmt))
            errs2 = formatter.validate(lang, trimmed, h2, tg_fmt, used, banned, max_subheads=max_subheads)
            errs2 += formatter.cover_errors(lang, spec.get("cover", {}), trimmed.strip().split("\n")[0].strip("*"))
            if not errs2:
                v = voice_check(lang, trimmed)
                if v.get("digest_like"):
                    errs2.append("voice too dry / digest-like: " + (v.get("problem") or "add the author's reaction to every paragraph"))
            if not errs2:
                bad = fact_check(item, trimmed, spec.get("facts", []), spec.get("cover"))
                errs2 = [unsupported_feedback(b) for b in bad]
            if not errs2:
                spec = dict(spec)
                spec["markup"] = trimmed
                spec["trimmed"] = True
                return spec, trimmed, h2
            errs = errs2
        feedback = errs
        last = spec
    raise PostRejected(feedback, item.get("id"))

def choose_format(st, lang):
    """Mostly long (preview-above-text) posts, some short (photo+caption). Never the same short-ratio streak of 3."""
    hist = st["fmt"].setdefault(lang, [])
    f = "photo" if random.random() < config.SHORT_POST_RATIO else "message"
    if len(hist) >= 2 and hist[-1] == hist[-2] == f: f = "photo" if f == "message" else "message"
    return f
