import logging
import sys
from logging.handlers import RotatingFileHandler

import config

_done = set()


def get(name):
    if name in _done:
        return logging.getLogger(name)
    config.LOG_DIR.mkdir(parents=True, exist_ok=True)
    lg = logging.getLogger(name)
    lg.setLevel(getattr(logging, config.LOG_LEVEL))
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)-10s %(message)s")

    # Rotating: this runs for months on a VPS and must not fill the disk.
    fh = RotatingFileHandler(config.LOG_DIR / "papertrader.log",
                             maxBytes=5_000_000, backupCount=5, encoding="utf-8")
    fh.setFormatter(fmt)
    lg.addHandler(fh)

    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    lg.addHandler(sh)
    lg.propagate = False
    _done.add(name)
    return lg
