"""Shared fixtures for the real-PostgreSQL integration tests."""

from __future__ import annotations

import os
import uuid
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError, ProgrammingError

if TYPE_CHECKING:
    from collections.abc import Generator

    from sqlalchemy.engine import URL


@pytest.fixture
def scratch_url() -> Generator[URL, None, None]:
    """Create an empty database on the test server, and drop it afterwards.

    Yields:
        The SQLAlchemy URL of the new, empty database.
    """
    raw = os.getenv("PPSM_TEST_DATABASE_URL") or os.getenv("DATABASE_URL")
    if not raw:
        pytest.skip("no test database URL set; integration test requires PostgreSQL")
    admin = create_engine(raw, isolation_level="AUTOCOMMIT")
    name = f"ppsm_scratch_{uuid.uuid4().hex[:10]}"
    try:
        with admin.connect() as conn:
            conn.execute(text(f'CREATE DATABASE "{name}"'))
    except OperationalError:
        admin.dispose()
        pytest.skip("PostgreSQL not reachable at the configured URL")
    except ProgrammingError:
        admin.dispose()
        pytest.skip("the test role may not create databases")
    try:
        yield admin.url.set(database=name)
    finally:
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()
