"""Cover generation (gpt-image-2) with a vision check that the headline text came out verbatim."""
import re, uuid
from . import config, llm, quota

PALETTES = [
 "Deep ultramarine (#1D1B5C) background with acid-lime (#CCE738) accents",
 "Warm cream (#FAF0E7) fading into a soft pink-lilac glow, black type, pink pill sticker",
 "Acid lime (#CAE617) background with red accents",
 "Near-black (#1C1A1D) background with yellow (#F5DA0F) rim light and accents",
 "Warm gold-brown background with cream accents",
]
LANG = {"ru": "Russian", "en": "English"}

def cover_text(cover):
    return [x.strip() for x in (cover.get("text", ""), cover.get("sticker", "")) if x and x.strip()]

def build_prompt(lang, cover, palette):
    q = (lambda s: f"«{s}»") if lang == "ru" else (lambda s: f'"{s}"')
    parts = [f"Square 1:1 cover for a {LANG[lang]}-language Telegram channel, editorial style, photoreal and a bit absurd: {cover['scene']}. "
             "The picture itself is the joke and must read without any text. "
             f"{palette}. Subject large, 55-70% of the frame."]
    txt, st = cover.get("text", "").strip(), cover.get("sticker", "").strip()
    if txt:
        parts.append(f"Overlay text in the lower third, bold humanist grotesque sans-serif in sentence case (not all caps), exactly: {q(txt)}; make one word of it the accent color.")
    if st:
        parts.append(f"A small rounded sticker with dark text next to it, exactly: {q(st)}.")
    if not txt and not st:
        parts.append("No text at all on the image.")
    parts.append("Fictional generic characters only, no real people or look-alikes. No logos, no watermarks, no other text, no bar, drinks or glassware.")
    return " ".join(parts)

def _norm(s): return re.sub(r"[^\w$%]+", "", s.lower())

def text_ok(b64, cover):
    want = cover_text(cover)
    r = llm.chat_json(config.CHECK_MODEL, 'Read ALL text visible on the image (ignore a tiny logo in a corner). Answer JSON {"lines": ["..."]} in reading order; empty list if no text.', "Transcribe the text.", images=[b64])
    got_lines = r.get("lines", [])
    got = _norm(" ".join(got_lines))
    if not want: return not got
    if len(got) > sum(len(_norm(w)) for w in want) + 6: return False       # extra text on the picture
    return all(_norm(w) in got for w in want)

def make_cover(lang, cover, st, post_id):
    used = st["palette"].setdefault(lang, [])
    choices = [i for i in range(len(PALETTES)) if i not in used[-2:]]
    pi = choices[len(st["sent"]) % len(choices)]
    prompt = build_prompt(lang, cover, PALETTES[pi])
    out = config.DATA_DIR / "covers" / f"{post_id}.png"
    for attempt in range(max(1, config.COVER_TRIES)):
        b64 = llm.image(prompt, out)
        try:
            if text_ok(b64, cover): break
        except Exception as ex:
            if quota.is_quota_exhausted_error(ex) or quota.is_transient_openai_error(ex):
                raise
            break
    used.append(pi)
    return out, prompt
