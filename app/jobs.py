"""One post, end to end."""
import json, time, uuid
from datetime import datetime
from . import config, state, digest, writer, images, formatter, telegram, backfill, quota

class TransientError(RuntimeError):
    """Temporary external failure (OpenAI quota/5xx/network). The slot should be retried later, not consumed."""

MAX_ITEM_FALLBACKS = 3

def build(lang, st, force_item=None, force_fmt=None, allow_fallback=True):
    """Pick news -> write -> cover -> payload. Sends nothing, mutates nothing except covers on disk.

    If writing one digest item is rejected (fact-check or other retries exhausted), try the next
    unused item instead of failing the slot, unless force_item is set.
    """
    used_here = set(st["used_items"].get(lang, {}))
    other = set().union(*[set(v) for k, v in st["used_items"].items() if k != lang]) if st["used_items"] else set()
    fmt = force_fmt or writer.choose_format(st, lang)
    skip, errors = set(), []
    attempts = 1 if (force_item or not allow_fallback) else MAX_ITEM_FALLBACKS
    item = None
    for i in range(attempts):
        item = digest.pick_by_id(force_item) if force_item else digest.pick(used_here, other, skip_ids=skip)
        if not item:
            break
        try:
            spec, markup, html_text = writer.write(lang, item, fmt)
            post_id = f"{lang}-{datetime.now():%Y%m%d-%H%M}-{uuid.uuid4().hex[:4]}"
            cover_path, img_prompt = images.make_cover(lang, spec["cover"], st, post_id)
            chat = config.CHANNELS[lang]["chat_id"]
            if fmt == "photo":
                payload = {"method": "sendPhoto", "photo_path": str(cover_path),
                           "params": {"chat_id": chat, "caption": html_text, "parse_mode": "HTML"}}
            else:
                if not config.PUBLIC_BASE_URL: raise RuntimeError("PUBLIC_BASE_URL is required for link-preview covers")
                payload = {"method": "sendMessage",
                           "params": {"chat_id": chat, "text": html_text, "parse_mode": "HTML",
                                      "link_preview_options": {"is_disabled": False, "url": f"{config.PUBLIC_BASE_URL}/covers/{post_id}.png",
                                                                "prefer_large_media": True, "show_above_text": True}}}
            meta = {"post_id": post_id, "lang": lang, "item": {k: item[k] for k in ("id", "url", "title", "sources")},
                    "fmt": fmt, "markup": markup, "skeleton": spec.get("skeleton", ""), "image_prompt": img_prompt,
                    "visible_chars": formatter.visible_len(html_text)}
            return payload, meta, spec
        except Exception as e:
            if quota.is_quota_exhausted_error(e) or quota.is_transient_openai_error(e) or backfill.is_quota_error(e):
                # Account-level or transient API failure: trying other items is pointless
                # and must not be reported as "items rejected". Bubble up as transient.
                raise TransientError(str(e)) from e
            errors.append(f"{item.get('id')}: {e}")
            skip.add(item["id"])
            print(f"[build] {lang} item {item.get('id')} failed ({e}); "
                  + ("trying next digest item" if i < attempts - 1 and not force_item else "no more fallbacks"),
                  flush=True)
            if force_item:
                break
            continue
    if errors:
        raise RuntimeError("all digest items failed: " + " | ".join(errors)[:500])
    raise RuntimeError("no unused digest items")

def publish(lang, st):
    payload, meta, spec = build(lang, st)
    res = telegram.send(payload)
    st["used_items"].setdefault(lang, {})[meta["item"]["id"]] = datetime.now().isoformat(timespec="seconds")
    st["fmt"].setdefault(lang, []).append(meta["fmt"])
    st["sent"].append({"lang": lang, "post_id": meta["post_id"], "message_id": res.get("message_id"), "item": meta["item"]["url"],
                       "at": datetime.now().isoformat(timespec="seconds")})
    state.add_phrase_entry(lang, formatter.journal_entry(meta["post_id"], meta["markup"], spec))
    state.save(st)
    return meta, res

def dry_run(lang, force_item=None, force_fmt=None):
    """Full generation, nothing sent, nothing recorded. Output in DATA_DIR/dryrun/<post_id>/."""
    st = state.load()
    payload, meta, spec = build(lang, st, force_item, force_fmt, allow_fallback=not force_item)
    d = config.DATA_DIR / "dryrun" / meta["post_id"]; d.mkdir(parents=True, exist_ok=True)
    (d / "payload.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    (d / "spec.json").write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")
    (d / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return d, meta

def publish_item(lang, st, item_id=None):
    """Generate and send one digest item (specific id, or the normal next-unused pick). Records it as used."""
    payload, meta, spec = build(lang, st, force_item=item_id or None, allow_fallback=not item_id)
    res = telegram.send(payload)
    st["used_items"].setdefault(lang, {})[meta["item"]["id"]] = datetime.now().isoformat(timespec="seconds")
    st["fmt"].setdefault(lang, []).append(meta["fmt"])
    st["sent"].append({"lang": lang, "post_id": meta["post_id"], "message_id": res.get("message_id"), "item": meta["item"]["url"],
                       "at": datetime.now().isoformat(timespec="seconds"), "kind": "backfill"})
    state.add_phrase_entry(lang, formatter.journal_entry(meta["post_id"], meta["markup"], spec))
    state.save(st)
    return meta, res
