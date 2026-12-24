"""python -m app.cli dry-run ru|en [item_id [photo|message]]   -> generate a full post into DATA_DIR/dryrun, send nothing
   python -m app.cli send-seed ru|en -> send the approved test post stored in seed_posts/ (needs POSTING_ENABLED=true)
   python -m app.cli schedule        -> print today's slots
   python -m app.cli publish-now ru|en -> generate and send one post now (needs POSTING_ENABLED=true); does not consume a clock slot
   python -m app.cli backfill-list    -> print the backfill queue
   python -m app.cli backfill-clear   -> drop queued backfill entries (keeps sent/failed/expired history)
   python -m app.cli quota-status     -> print the OpenAI quota backoff state
   python -m app.cli quota-reset      -> clear the OpenAI quota backoff so calls resume"""
import json, sys, shutil
from . import config, state, jobs, telegram, quota

def main():
    state.init(); cmd = sys.argv[1]
    if cmd == "dry-run":
        a = sys.argv[3:]; d, meta = jobs.dry_run(sys.argv[2], a[0] if a else None, a[1] if len(a) > 1 else None); print("dry-run saved to", d, "| chars", meta["visible_chars"], "| fmt", meta["fmt"], "|", meta["item"]["url"])
    elif cmd == "schedule":
        for k in config.CHANNELS: print(k, [t.strftime("%H:%M") for t in config.slots_for(k)])
    elif cmd == "send-seed":
        if not config.POSTING_ENABLED: sys.exit("POSTING_ENABLED is false: refusing to send")
        lang = sys.argv[2]; d = config.ROOT / "seed_posts" / lang
        payload = json.loads((d / "payload.json").read_text(encoding="utf-8"))
        if payload["method"] == "sendPhoto": payload["photo_path"] = str(d / "cover.png")
        else: payload["params"]["link_preview_options"]["url"] = f"{config.PUBLIC_BASE_URL}/covers/seed_{lang}.png"
        res = telegram.send(payload); print("sent message_id", res.get("message_id"))
        # journal it so the autoposter never repeats these phrases or this news item
        from . import formatter, digest
        from datetime import datetime
        meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
        state.add_phrase_entry(lang, formatter.journal_entry(f"seed-{lang}", meta["markup"], meta))
        st = state.load()
        try:
            for it in digest.list_items(40):
                if set(digest.load_item(it)["sources"]) & set(meta.get("sources", [])):
                    st["used_items"].setdefault(lang, {})[it["id"]] = datetime.now().isoformat(timespec="seconds")
        except Exception as e: print("could not mark digest item:", e)
        st["sent"].append({"lang": lang, "post_id": f"seed-{lang}", "message_id": res.get("message_id")}); state.save(st)
    elif cmd == "publish-now":
        if not config.POSTING_ENABLED: sys.exit("POSTING_ENABLED is false: refusing to send")
        lang = sys.argv[2]
        st = state.load()
        meta, res = jobs.publish(lang, st)
        print("sent", lang, "message_id", res.get("message_id"), "item", meta["item"]["url"], "post", meta["post_id"])
    elif cmd == "backfill-list":
        from . import backfill
        print(json.dumps({"counts": backfill.counts(), "quota": quota.snapshot()}, ensure_ascii=False))
        for e in backfill.summary(): print(json.dumps(e, ensure_ascii=False))
    elif cmd == "backfill-add":
        from . import backfill
        lang, item, when = sys.argv[2], sys.argv[3], sys.argv[4]
        note = sys.argv[5] if len(sys.argv) > 5 else ""
        print("added" if backfill.add(lang, "" if item == "-" else item, "", when, note) else "already in queue")
    elif cmd == "backfill-clear":
        from . import backfill
        print("cleared", backfill.clear_queued())
    elif cmd == "quota-status":
        print(json.dumps(quota.snapshot(), ensure_ascii=False, indent=2))
    elif cmd == "quota-reset":
        print(json.dumps(quota.reset(reason="cli"), ensure_ascii=False, indent=2))
    else: sys.exit(__doc__)
if __name__ == "__main__": main()
