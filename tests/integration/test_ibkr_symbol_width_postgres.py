"""Real-PostgreSQL check that 21-character option symbols persist.

SQLite does not enforce ``VARCHAR(n)``, so the unit suite could not see that an
OCC-style option symbol (IBKR pads the root to six characters, giving 21
characters in all) overflowed the old ``VARCHAR(20)`` symbol columns. On
PostgreSQL the nightly import aborted with ``StringDataRightTruncation``, which
also stopped the account totals that depend on it. Skipped when no PostgreSQL
test database is reachable.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from security_master.extractor.ibkr_flex import IBKRFlexImportService
from security_master.extractor.ibkr_positions import IBKRPositionsImportService
from security_master.storage import (  # noqa: F401  -- register every table
    account_models,
    balance_models,
    entity,
    pp_models,
    transaction_models,
)
from security_master.storage.models import Base
from security_master.storage.position_models import InteractiveBrokersOpenPosition
from security_master.storage.transaction_models import InteractiveBrokersTransaction
from security_master.storage.views import create_all_views, drop_all_views

if TYPE_CHECKING:
    from collections.abc import Generator

pytestmark = [pytest.mark.integration, pytest.mark.database]

# Root padded to six characters, then YYMMDD, C/P, and strike x 1000 (8 digits).
OPTION_SYMBOL = "SYNTH  261218C00190000"
UNDERLYING = "SYNTH"

_POSITIONS = f"""<?xml version="1.0"?>
<FlexQueryResponse><FlexStatements><FlexStatement>
  <OpenPositions>
    <OpenPosition accountId="U9990001" conid="2001" symbol="{OPTION_SYMBOL}"
        description="SYNTH 18DEC26 190 C" position="1" positionValue="12.34"
        currency="USD" reportDate="20261218" assetCategory="OPT"/>
  </OpenPositions>
</FlexStatement></FlexStatements></FlexQueryResponse>
"""

_TRADES = f"""<?xml version="1.0"?>
<FlexQueryResponse><FlexStatements><FlexStatement>
  <Trades>
    <Trade tradeDate="12/18/2026" buySell="BUY" proceeds="-1234.00" currency="USD"
        description="SYNTH 18DEC26 190 C" symbol="{OPTION_SYMBOL}"
        underlyingSymbol="{UNDERLYING}" tradeID="SYNTHOPT1" quantity="1"
        tradePrice="12.34" accountId="U9990001"/>
  </Trades>
</FlexStatement></FlexStatements></FlexQueryResponse>
"""


@pytest.fixture
def session() -> Generator[Session, None, None]:
    """Yield a session whose writes are rolled back, on a freshly built schema.

    Yields:
        A session joined to an outer transaction that is never committed.
    """
    url = os.getenv("PPSM_TEST_DATABASE_URL") or os.getenv("DATABASE_URL")
    if not url:
        pytest.skip("no test database URL set; integration test requires PostgreSQL")
    engine = create_engine(url)
    try:
        engine.connect().close()
    except OperationalError:
        engine.dispose()
        pytest.skip(
            "PostgreSQL not reachable at the configured URL; "
            "integration test requires a live database"
        )
    if "test" not in (engine.url.database or "").lower():
        engine.dispose()
        pytest.skip("refusing to rebuild the schema of a non-test database")
    # Rebuild so a schema left by an older run (with narrower columns) cannot
    # mask or fake the result.
    drop_all_views(engine)
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    create_all_views(engine)
    connection = engine.connect()
    outer = connection.begin()
    sess = Session(bind=connection, join_transaction_mode="create_savepoint")
    try:
        yield sess
    finally:
        sess.close()
        outer.rollback()
        connection.close()
        engine.dispose()


def test_option_symbol_persists_in_open_positions(session: Session) -> None:
    summary = IBKRPositionsImportService(session).import_from_string(_POSITIONS)
    assert summary.positions == 1
    stored = session.scalars(select(InteractiveBrokersOpenPosition.symbol)).one()
    assert stored == OPTION_SYMBOL


def test_option_symbol_persists_in_broker_trades(session: Session) -> None:
    summary = IBKRFlexImportService(session).import_from_string(_TRADES)
    assert summary.trades == 1
    row = session.scalars(select(InteractiveBrokersTransaction)).one()
    assert row.symbol == OPTION_SYMBOL
    assert row.underlying_symbol == UNDERLYING
