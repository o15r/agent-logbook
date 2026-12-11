"""Database access (PostgreSQL via psycopg 3 and a connection pool)."""
from contextlib import contextmanager
from pathlib import Path

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from . import config

_pool: ConnectionPool | None = None


def open_pool() -> None:
    global _pool
    if _pool is None:
        _pool = ConnectionPool(
            config.DATABASE_URL, min_size=1, max_size=10, kwargs={"row_factory": dict_row}, open=True
        )
        _pool.wait(timeout=60)


def close_pool() -> None:
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None


@contextmanager
def conn():
    """A connection inside a transaction: commit on success, rollback on error."""
    open_pool()
    with _pool.connection() as c:
        yield c


def migrate() -> None:
    sql = (Path(__file__).parent / "schema.sql").read_text(encoding="utf-8")
    with conn() as c:
        c.execute("SELECT pg_advisory_lock(4711)")
        try:
            c.execute(sql)
        finally:
            c.execute("SELECT pg_advisory_unlock(4711)")
