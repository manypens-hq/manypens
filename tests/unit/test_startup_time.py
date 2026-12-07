"""Startup time of an instance: under parallel load the tests wait up to 30 s for an instance to start
(tests/conftest.py, _start_app). So that this limit does not hide a start that has become slower, this test measures
the start without parallel load (marker serial) and fails above 10 s."""

import time

from conftest import _start_app, create_database, drop_database

LIMIT_S = 10.0


def test_instance_starts_within_ten_seconds(tmp_path):
    db_url = create_database()
    proc = None
    try:
        start = time.monotonic()
        proc, url = _start_app(db_url, tmp_path / "app.log")
        took = time.monotonic() - start
        assert proc.poll() is None, (tmp_path / "app.log").read_text()[-2000:]
        assert took <= LIMIT_S, f"the start took {took:.1f} s (at most {LIMIT_S:g} s), instance {url}"
    finally:
        if proc is not None:
            proc.terminate()
            proc.wait(timeout=10)
        drop_database(db_url)
