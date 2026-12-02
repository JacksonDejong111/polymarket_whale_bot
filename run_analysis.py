"""Run every analysis stage in order, once collection has finished.

Stages are idempotent: positions and metrics are rebuilt from scratch each time,
so this can be re-run after more fills arrive. Step 4 stages are skipped
automatically when the gate does not pass -- that is enforced by run_gate.py
writing no candidates, not by a flag here.
"""

import importlib
import sys
import time

from pmlib import db, log

LOGGER = log.get("run_analysis")

STAGES = [
    ("recategorize", "re-apply the market category classifier"),
    ("build_positions", "reconstruct positions from fills + resolution"),
    ("compute_metrics", "step 2 metrics per wallet per period"),
    ("classify_mm", "flag market-maker-like wallets"),
    ("run_gate", "step 3 -- the gate"),
    ("make_charts", "charts"),
    ("make_report", "assemble REPORT.md"),
]

GATED_STAGES = [
    ("measure_decay", "step 4 -- edge decay (gate survivors only)"),
    ("analyze_candidates", "per-candidate deep dive + mix analysis"),
]


def run(name, desc):
    LOGGER.info("=== %s : %s ===", name, desc)
    t = time.time()
    mod = importlib.import_module(name)
    try:
        rc = mod.main()
    except Exception as e:
        LOGGER.error("%s FAILED: %s", name, e, exc_info=True)
        return 1
    LOGGER.info("=== %s done in %.1fs (rc=%s) ===", name, time.time() - t, rc)
    return rc or 0


def main():
    for name, desc in STAGES:
        if run(name, desc):
            LOGGER.error("stopping: %s failed", name)
            return 1

    con = db.connect()
    n = con.execute(
        "SELECT COUNT(*) c FROM collection_state WHERE job='candidates' AND status='done'"
    ).fetchone()["c"]
    con.close()
    if not n:
        LOGGER.info("gate did not pass -- skipping step 4 entirely (%d candidates)", n)
        LOGGER.info("report is at reports/REPORT.md")
        return 0

    LOGGER.info("gate passed with %d candidates -- running step 4", n)
    for name, desc in GATED_STAGES:
        run(name, desc)
    run("make_charts", "charts (refresh with decay data)")
    run("make_report", "assemble REPORT.md (refresh)")
    LOGGER.info("report is at reports/REPORT.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
