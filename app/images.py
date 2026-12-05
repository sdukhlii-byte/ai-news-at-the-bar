"""Cover generation (gpt-image-2) with a vision check that the headline text came out verbatim."""
import re, uuid
from . import config, llm

PALETTES = [
 "Deep ultramarine (#1D1B5C) background with acid-lime (#CCE738) accents",
 "Warm cream (#FAF0E7) fading into a soft pink-lilac glow, black type, pink pill sticker",
 "Acid lime (#CAE617) background with red accents",
 "Near-black (#1C1A1D) background with yellow (#F5DA0F) rim light and accents",
 "Warm gold-brown background with cream accents",
]
LANG = {"ru": "Russian", "en": "English"}

def build_prompt(lang, cover, palette):
    lines = " / ".join(f"«{l}»" if lang == "ru" else f'"{l}"' for l in cover["headline_lines"])
    st = f"«{cover['sticker']}»" if lang == "ru" else f'"{cover["sticker"]}"'
    return (f"Square 1:1 news cover for a {LANG[lang]}-language Telegram channel, editorial style: {cover['scene']}. "
            f"{palette}. Subject large, 55-70% of the frame. Overlay text in the lower left in very heavy condensed white sans-serif capitals, "
            f"exactly these lines in {LANG[lang]}: {lines}. Above the headline a small rounded sticker with dark text (or dark sticker with light text), exactly: {st}. "
            "Clean, high contrast, flat graphic text over photo. Fictional generic characters only, no real people or look-alikes. No logos, no watermarks, no other text.")

def _norm(s): return re.sub(r"[^\w$%]+", "", s.lower())

def text_ok(b64, cover):
    r = llm.chat_json(config.CHECK_MODEL, 'Read all overlay text on the image. Answer JSON {"lines": ["..."]} in reading order.', "Transcribe the overlay text.", images=[b64])
    got = _norm(" ".join(r.get("lines", [])))
    return all(_norm(l) in got for l in cover["headline_lines"] + [cover["sticker"]])

def make_cover(lang, cover, st, post_id):
    used = st["palette"].setdefault(lang, [])
    choices = [i for i in range(len(PALETTES)) if i not in used[-2:]]
    pi = choices[len(st["sent"]) % len(choices)]
    prompt = build_prompt(lang, cover, PALETTES[pi])
    out = config.DATA_DIR / "covers" / f"{post_id}.png"
    for attempt in range(3):
        b64 = llm.image(prompt, out)
        try:
            if text_ok(b64, cover): break
        except Exception: break
    used.append(pi)
    return out, prompt
