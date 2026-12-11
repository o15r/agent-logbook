"""Test setup: needs a PostgreSQL database that may be wiped.

  LOGBOOK_TEST_DATABASE_URL=postgresql://user:pw@localhost:5432/logbook_test pytest
"""
import os

import psycopg
import pytest

TEST_DB = os.environ.get("LOGBOOK_TEST_DATABASE_URL")
if not TEST_DB:
    pytest.skip("LOGBOOK_TEST_DATABASE_URL not set", allow_module_level=True)

os.environ["LOGBOOK_DATABASE_URL"] = TEST_DB
os.environ.setdefault("LOGBOOK_SECRET_KEY", "test-secret-key-test-secret-key-0123456789")
os.environ["LOGBOOK_COOKIE_SECURE"] = "0"

from fastapi.testclient import TestClient  # noqa: E402

from logbook import db, sources  # noqa: E402
from logbook.main import app  # noqa: E402


@pytest.fixture()
def client():
    db.close_pool()
    with psycopg.connect(TEST_DB, autocommit=True) as c:
        c.execute("DROP SCHEMA public CASCADE")
        c.execute("CREATE SCHEMA public")
    with TestClient(app) as tc:
        yield tc
    db.close_pool()


@pytest.fixture()
def token(client):
    _, tok = sources.create("test hook", "hook")
    return tok
