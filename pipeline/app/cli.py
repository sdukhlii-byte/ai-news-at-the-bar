"""CLI (Railway shell or local):
  python -m app.cli dry-run digest|hot [--since-hours N]   full pipeline, publishes nothing, saves to DATA_DIR/dryrun
  python -m app.cli status                                 dedup counts, spend, slots
  python -m app.cli ping                                   does the OpenAI key have credits
  python -m app.cli import-sent <sent.json> <hot-sent.json> merge Добби's latest dedup files (cutover)
"""
import json, sys, zoneinfo
from datetime import datetime, timedelta
from pathlib import Path
from . import config, db, llm, pipeline

def main(a):
    db.seed_if_empty()
    if not a: print(__doc__); return
    if a[0] == "dry-run":
        since = None
        if "--since-hours" in a:
            since = datetime.now(zoneinfo.ZoneInfo(config.TZ)) - timedelta(hours=float(a[a.index("--since-hours") + 1]))
        fn = pipeline.run_digest if a[1] == "digest" else pipeline.run_hot
        try:
            res = fn(dry=True, since=since)
        except llm.QuotaError as e:
            print(f"WAITING: {e}"); sys.exit(3)
        print(json.dumps({k: res.get(k) for k in ("status", "dir", "candidates", "items", "spend_usd", "factcheck")}, ensure_ascii=False, indent=1))
    elif a[0] == "status":
        print(json.dumps({"dedup": db.counts(), "month_usd": db.month_spend(), "next_issue": db.kv_get("next_issue"),
                          "slots": db.last_slots(10)}, ensure_ascii=False, indent=1))
    elif a[0] == "ping":
        print(llm.ping())
    elif a[0] == "import-sent":
        print("new urls:", db.import_sent(Path(a[1]), Path(a[2])))
    else:
        print(__doc__)

if __name__ == "__main__":
    main(sys.argv[1:])
