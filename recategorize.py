"""Re-apply the category classifier to every stored market.

Categories are derived from slug/question text that is already stored, so
improving the classifier does not require refetching anything. Run this after
changing pmlib/categorize.py.

Writes in batches so the write lock is held in short bursts -- a single
transaction over 2.8M rows blocks every other process on the database.
"""

import sys

import config
from pmlib import categorize, db, log

LOGGER = log.get("recategorize")
JOB = "recategorize"
BATCH = 20_000


def main():
    con = db.init()
    db.log_event(con, JOB, "start")
    rcon = db.connect()
    cur = rcon.execute("SELECT condition_id, slug, question, raw_category, category FROM markets")

    changed = total = 0
    pending = []
    for r in cur:
        total += 1
        cat = categorize.classify(r["slug"], r["question"], r["raw_category"])
        if cat != r["category"]:
            pending.append((cat, r["condition_id"]))
        if len(pending) >= BATCH:
            con.executemany("UPDATE markets SET category=? WHERE condition_id=?", pending)
            con.commit()
            changed += len(pending)
            pending.clear()
            LOGGER.info("%d/%d scanned, %d recategorised", total, total, changed)
    if pending:
        con.executemany("UPDATE markets SET category=? WHERE condition_id=?", pending)
        con.commit()
        changed += len(pending)
    rcon.close()

    LOGGER.info("scanned %d markets, changed %d", total, changed)
    for r in con.execute(
        """SELECT category, COUNT(*) n, SUM(volume) v FROM markets
           GROUP BY category ORDER BY v DESC"""
    ):
        LOGGER.info("  %-9s %9d markets  $%s volume", r["category"], r["n"],
                    f"{r['v'] or 0:,.0f}")
    db.log_event(con, JOB, "done", f"{changed} changed")
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
