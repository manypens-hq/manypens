"""Every line of the application log, from the application and from the access log, carries a timestamp."""

import io
import json
import logging
import logging.config
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "packages" / "core" / "src" / "manypens" / "log_config.json"


def test_log_lines_of_app_and_access_carry_a_timestamp():
    cfg = json.loads(CONFIG.read_text())
    root, access = logging.getLogger(), logging.getLogger("uvicorn.access")
    saved = (root.handlers[:], root.level, access.handlers[:], access.level, access.propagate)
    out = io.StringIO()
    try:
        logging.config.dictConfig(cfg)
        root.handlers[0].stream = access.handlers[0].stream = out
        logging.getLogger("manypens.realtime").info("Sample")
        access.info('%s - "%s %s HTTP/%s" %d', "127.0.0.1:1", "GET", "/x", "1.1", 200)
    finally:
        root.handlers[:], root.level = saved[0], saved[1]
        access.handlers[:], access.level, access.propagate = saved[2], saved[3], saved[4]
    lines = out.getvalue().splitlines()
    stamp = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d{4} ")
    assert len(lines) == 2 and all(stamp.match(line) for line in lines), lines
    assert "manypens.realtime: Sample" in lines[0] and '"GET /x HTTP/1.1" 200' in lines[1]


def test_the_access_log_shows_no_words_of_a_search():
    from manypens.core.oauth import ACCESS_LOG_MASK

    path = "/api/workspaces/1b0c/search?app=draw&q=salary%20of%20ben&limit=5"
    record = logging.LogRecord(
        "uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:1", "GET", path, "1.1", 200), None,
    )  # fmt: skip
    assert ACCESS_LOG_MASK.filter(record)
    line = record.getMessage()
    assert "salary" not in line
    assert '"GET /api/workspaces/1b0c/search?app=draw&q=***&limit=5 HTTP/1.1" 200' in line
