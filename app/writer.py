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
 "cover": {"scene": "English description of ONE generic fictional character/scene, photoreal, no real or look-alike public figures, no brand logos",
           "headline_lines": ["2-3 short lines, CAPS, <=20 chars each, in the post language"],
           "sticker": "<=28 chars, lowercase, second meaning/jab, in the post language"},
 "facts": ["every number, name, date, quote used in the post, each as it appears in the SOURCE"]
}"""

def _prompt(lang, item, fmt, used, feedback):
    ch = config.CHANNELS[lang]
    target = ("SHORT format: visible length 600-950 characters, at most 1 subheading, at most 1 quote." if fmt == "photo"
              else "LONG format: visible length 1100-1900 characters, 1-2 subheadings, 1-2 quotes.")
    lang_name = "Russian" if lang == "ru" else "English"
    system = (f"You write posts for a Telegram channel ({ch['handle']}) that retells AI news as bar-counter tales, in {lang_name}.\n"
              "Follow the style guide strictly. NEVER invent facts, numbers, names, quotes or motives: use only the SOURCE. "
              "Attribute doubtful claims ('per the founder', 'со слов'). No hashtags, no calls to subscribe, no gambling promotion. "
              "Do not draw or describe real people on the cover. "
              "Tone: hint, don't explain. Irony is the voice, not a garnish: the hook must already be a contradiction in the facts "
              "(official winner vs who actually sold; they passed, then led the round; a self-reported number nobody checked). "
              "After a fact, one short deadpan aside — never a recap, never 'here's why it matters', never a press summary with a joke stapled on. "
              "Subheadings are punches or ironic labels, not table-of-contents lines. Use the subject's own words against them when the source supports it. "
              "Never spell out the joke, never moralize, leave the last beat to the reader. If the draft could run without the irony, rewrite. "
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

def fact_check(item, markup, facts):
    src = (item["summary"] + "\n" + item["why"] + "\n" + "\n".join(t for _, t in item.get("source_texts", [])))[:20000]
    r = llm.chat_json(config.CHECK_MODEL,
        "You are a fact checker. For each CHECKABLE claim in the POST (numbers, amounts, dates, names, titles, quotes, who-did-what) decide whether the SOURCE supports it. "
        "Paraphrase, translation, rounding of wording, jokes, rhetorical framing, the narrator's opinion and obvious summaries are NOT claims; ignore them. "
        'Answer JSON: {"claims": [{"claim": "...", "supported": true|false, "evidence": "short quote from SOURCE or empty"}]}. supported=false only if the SOURCE contradicts it or has nothing about it.',
        f"SOURCE:\n{src}\n\nPOST:\n{markup}")
    return [c["claim"] for c in r.get("claims", []) if c.get("supported") is False]

def write(lang, item, fmt, tries=4):
    used = state.phrases(lang)["used"]; banned = _banned(lang)
    feedback, last = [], None
    for attempt in range(tries):
        system, user = _prompt(lang, item, fmt, used, feedback)
        spec = llm.chat_json(config.TEXT_MODEL, system, user)
        markup = spec["markup"].strip()
        h = formatter.to_tg_html(markup)
        errs = formatter.validate(lang, markup, h, "photo" if fmt == "photo" else "message", used, banned,
                                  max_subheads=2 if lang == "en" else 3)
        if not errs:
            bad = fact_check(item, markup, spec.get("facts", []))
            errs = [f"unsupported by source: {b}" for b in bad]
        if not errs: return spec, markup, h
        feedback, last = errs, spec
    raise RuntimeError("post rejected after retries: " + "; ".join(feedback)[:400])

def choose_format(st, lang):
    """Mostly long (preview-above-text) posts, some short (photo+caption). Never the same short-ratio streak of 3."""
    hist = st["fmt"].setdefault(lang, [])
    f = "photo" if random.random() < config.SHORT_POST_RATIO else "message"
    if len(hist) >= 2 and hist[-1] == hist[-2] == f: f = "photo" if f == "message" else "message"
    return f
