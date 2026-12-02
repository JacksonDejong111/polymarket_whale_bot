import logging
import sys
from datetime import datetime

import config

_configured = set()


def get(name):
    if name in _configured:
        return logging.getLogger(name)
    config.LOG_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.utcnow().strftime("%Y%m%d")
    logger = logging.getLogger(name)
    logger.setLevel(getattr(logging, config.LOG_LEVEL))
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)-18s %(message)s")

    fh = logging.FileHandler(config.LOG_DIR / f"{name}.{stamp}.log", encoding="utf-8")
    fh.setFormatter(fmt)
    logger.addHandler(fh)

    # Windows consoles default to cp1252; a single non-ASCII character in a log
    # line would otherwise raise UnicodeEncodeError and kill a long collection
    # run outright. Reconfigure rather than rely on the console's codepage.
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    logger.addHandler(sh)

    logger.propagate = False
    _configured.add(name)
    return logger
