"""The count of open connections to PostgreSQL that the check after each test module relies on.

It walks every object of the process, and other threads may still end while it does. A weak
reference proxy whose object is already gone must not break the count, and a live proxy of a
connection is not a connection of its own."""

import sys
import weakref
from types import SimpleNamespace

from conftest import open_database_connections


class Connection:
    """Stands in for psycopg.Connection, so that the count runs without PostgreSQL."""

    closed = False


class Other:
    pass


def count_while_alive(monkeypatch, *objects):
    """The count while the given objects are still referred to."""
    monkeypatch.setitem(sys.modules, "psycopg", SimpleNamespace(Connection=Connection))
    return open_database_connections()


def test_a_proxy_whose_object_is_gone_is_passed_over(monkeypatch):
    gone = Other()
    proxies = [weakref.proxy(gone)]
    del gone

    assert count_while_alive(monkeypatch, proxies) == 0


def test_a_live_proxy_of_a_connection_does_not_count_it_twice(monkeypatch):
    connection = Connection()
    proxies = [weakref.proxy(connection)]

    assert count_while_alive(monkeypatch, connection, proxies) == 1
