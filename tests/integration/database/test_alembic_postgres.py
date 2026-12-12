"""Run the Alembic migrations against a real PostgreSQL server.

Every other migration test runs on SQLite built from ``Base.metadata``, so the
migration files themselves (and the manual-mark guard in the account_balances
downgrade) were never executed. This builds a throwaway database on the
configured server, upgrades it to head, checks it matches the models, walks it
down to base and back up, and checks the downgrade guard. Alembic runs in a
subprocess so its ``fileConfig`` call cannot disable loggers in this process.

Skipped when no PostgreSQL is reachable or the role may not create databases.
"""

from __future__ import annotations

import os
import subprocess  # nosec B404  -- fixed argv, no shell, test-only
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

if TYPE_CHECKING:
    from sqlalchemy.engine import URL

pytestmark = [pytest.mark.integration, pytest.mark.database]

_REPO_ROOT = Path(__file__).resolve().parents[3]
_BEFORE_BALANCES_REVISION = (
    "c5f2d80b6e37"  # pragma: allowlist secret -- Alembic revision id
)


def _alembic(url: URL, *args: str) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "DATABASE_URL": url.render_as_string(hide_password=False),
    }
    return subprocess.run(  # noqa: S603  # nosec B603  -- fixed argv, no shell
        [sys.executable, "-m", "alembic", *args],
        cwd=_REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )


def _public_tables(url: URL) -> set[str]:
    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            rows = conn.execute(
                text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
            )
            return {r[0] for r in rows}
    finally:
        engine.dispose()


def test_upgrade_matches_models_and_round_trips(scratch_url: URL) -> None:
    up = _alembic(scratch_url, "upgrade", "head")
    assert up.returncode == 0, up.stderr
    assert {"account_balances", "ibkr_cash_report", "ibkr_open_positions"} <= (
        _public_tables(scratch_url)
    )

    # No drift between the migrated schema and the ORM models.
    check = _alembic(scratch_url, "check")
    assert check.returncode == 0, check.stdout + check.stderr

    down = _alembic(scratch_url, "downgrade", "base")
    assert down.returncode == 0, down.stderr
    assert _public_tables(scratch_url) == {"alembic_version"}

    again = _alembic(scratch_url, "upgrade", "head")
    assert again.returncode == 0, again.stderr


def test_downgrade_refuses_to_drop_manual_marks(scratch_url: URL) -> None:
    assert _alembic(scratch_url, "upgrade", "head").returncode == 0
    engine = create_engine(scratch_url)
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO account_balances (account_key, display_name, "
                    "entity_id, category, source, value, currency, as_of, "
                    "entered_by, entered_at) VALUES ('pp:bank:0003', 'Synthetic', "
                    "'22222222-2222-4222-8222-222222222222', 'Cash', 'manual_mark', "
                    "12.34, 'USD', '2026-12-10', 'tester', now())"
                )
            )
    except DBAPIError:
        pytest.fail("could not insert the synthetic manual mark")
    finally:
        engine.dispose()

    refused = _alembic(scratch_url, "downgrade", _BEFORE_BALANCES_REVISION)
    assert refused.returncode != 0
    assert "cannot be regenerated" in refused.stderr
    assert "account_balances" in _public_tables(scratch_url)
