"""Run the balances reader role scripts on a real PostgreSQL server.

``tests/unit/test_balances_reader_sql.py`` only reads the script text. This runs
``scripts/sql/balances_reader_group.sql`` and the login template against a
scratch database, connects as the resulting role, and checks that it can read
``account_balances`` and nothing else. Roles are cluster-wide, so the test needs
a superuser, uses throwaway names and passwords, and drops what it created.
The ``\\password`` prompt line of the template is skipped (it needs a terminal);
the role is given a random password with ``ALTER ROLE`` instead.

Skipped when no PostgreSQL is reachable or the test role is not a superuser.
"""

from __future__ import annotations

import secrets
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError, ProgrammingError

from security_master.storage import balance_models

if TYPE_CHECKING:
    from collections.abc import Generator

    from sqlalchemy.engine import URL

pytestmark = [pytest.mark.integration, pytest.mark.database]

_SCRIPTS = Path(__file__).resolve().parents[3] / "scripts" / "sql"
_GROUP = "balances_reader"
_ENTITY = "22222222-2222-4222-8222-222222222222"


def _run_script(engine_url: URL, sql: str) -> None:
    engine = create_engine(engine_url, isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            conn.exec_driver_sql(sql.replace("%", "%%"))
    finally:
        engine.dispose()


@pytest.fixture
def reader(scratch_url: URL) -> Generator[URL, None, None]:
    """Create the group and a login role in a scratch database.

    Args:
        scratch_url: An empty scratch database on the test server.

    Yields:
        The URL a reader would use (the throwaway login role and password).
    """
    admin = create_engine(scratch_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        if not conn.execute(
            text("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")
        ).scalar_one():
            admin.dispose()
            pytest.skip("creating roles needs a PostgreSQL superuser")
        group_existed = bool(
            conn.execute(
                text("SELECT 1 FROM pg_roles WHERE rolname = :n"), {"n": _GROUP}
            ).scalar()
        )
    balance_models.AccountBalance.__table__.create(bind=admin)
    login = f"ppsm_reader_{secrets.token_hex(4)}"
    password = secrets.token_urlsafe(24)
    # Other tables the reader must not see, in the public schema and elsewhere.
    with admin.connect() as conn:
        conn.execute(text("CREATE TABLE public.other_table (a int)"))
        conn.execute(text("CREATE SCHEMA other_schema"))
        conn.execute(text("CREATE TABLE other_schema.t (a int)"))
    try:
        _run_script(scratch_url, (_SCRIPTS / "balances_reader_group.sql").read_text())
        template = (_SCRIPTS / "balances_reader_login.sql").read_text()
        statements = [
            line
            for line in template.splitlines()
            if not line.startswith(("--", "\\password"))
        ]
        _run_script(
            scratch_url,
            "\n".join(statements).replace(':"login_role"', f'"{login}"'),
        )
        with admin.connect() as conn:
            conn.execute(text(f"ALTER ROLE \"{login}\" PASSWORD '{password}'"))
            conn.execute(
                text(
                    "INSERT INTO account_balances (account_key, display_name, "
                    "entity_id, category, source, value, currency, as_of, "
                    "entered_by, entered_at) VALUES ('pp:bank:0003', 'Synthetic', "
                    ":entity, 'Cash', 'manual_mark', 12.34, 'USD', "
                    "'2026-12-10', 'tester', now())"
                ),
                {"entity": _ENTITY},
            )
        yield scratch_url.set(username=login, password=password)
    finally:
        with admin.connect() as conn:
            conn.execute(text(f'DROP OWNED BY "{login}"'))
            conn.execute(text(f'DROP ROLE IF EXISTS "{login}"'))
            if not group_existed:
                conn.execute(text(f"DROP OWNED BY {_GROUP}"))
                conn.execute(text(f"DROP ROLE IF EXISTS {_GROUP}"))
        admin.dispose()


def _denied(engine_url: URL, sql: str) -> bool:
    """Return True when the statement is refused for lack of a privilege."""
    engine = create_engine(engine_url, isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            # The login role starts read-only; switch that off so a refusal can
            # only come from the missing grant, as the access document does.
            conn.execute(text("SET default_transaction_read_only = off"))
            conn.execute(text(sql))
    except ProgrammingError as exc:
        return "permission denied" in str(exc.orig)
    except DBAPIError:
        return False
    finally:
        engine.dispose()
    return False


def test_reader_reads_account_balances(reader: URL) -> None:
    engine = create_engine(reader)
    try:
        with engine.connect() as conn:
            value = conn.execute(
                text("SELECT value FROM account_balances")
            ).scalar_one()
            read_only = conn.execute(
                text("SHOW default_transaction_read_only")
            ).scalar_one()
    finally:
        engine.dispose()
    assert str(value) == "12.34"
    assert read_only == "on"


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO account_balances (account_key) VALUES ('pp:x:0001')",
        "UPDATE account_balances SET value = 0",
        "DELETE FROM account_balances",
        "TRUNCATE account_balances",
        "SELECT * FROM public.other_table",
        "SELECT * FROM other_schema.t",
        "CREATE TABLE public.reader_made (a int)",
        "SELECT nextval('account_balances_id_seq')",
    ],
)
def test_reader_is_refused_everything_else(reader: URL, sql: str) -> None:
    assert _denied(reader, sql), sql


def test_reader_sees_only_account_balances_in_the_information_schema(
    reader: URL,
) -> None:
    engine = create_engine(reader)
    try:
        with engine.connect() as conn:
            names = {
                r[0]
                for r in conn.execute(
                    text(
                        "SELECT table_schema || '.' || table_name "
                        "FROM information_schema.tables "
                        "WHERE table_schema NOT IN ('pg_catalog', 'information_schema')"
                    )
                )
            }
    finally:
        engine.dispose()
    assert names == {"public.account_balances"}
