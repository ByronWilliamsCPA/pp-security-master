"""widen symbol columns for 21-character option symbols

An OCC option symbol is 21 characters (IBKR pads the root to six), but the
broker tables stored ``symbol`` in ``VARCHAR(20)``. SQLite ignores the length, so
only a real PostgreSQL import showed it: any option position or trade aborted
the nightly import with ``StringDataRightTruncation``, and the account totals
that depend on that import never ran.

Widens ``symbol`` to 32 on the four per-institution transaction tables and on
``ibkr_open_positions``, and ``underlying_symbol`` on the IBKR transactions
table. ``transactions_consolidated.symbol`` is left alone: the reporting views
read it and PostgreSQL cannot retype a column a view uses.

``v_ibkr_position_reconciliation`` (created by 32b7a96122d0) reads
``ibkr_open_positions.symbol``, so it is dropped before the change and recreated
from that migration's own SQL afterwards.

Increasing the length of a ``VARCHAR`` is a catalog-only change in PostgreSQL
(no table rewrite), so the upgrade is fast.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import sqlalchemy as sa
from alembic import op

revision = (
    "e7b3d41c9a52"  # pragma: allowlist secret -- Alembic revision id, not a secret
)
down_revision = (
    "a1c4e7b90d21"  # pragma: allowlist secret -- Alembic revision id, not a secret
)
branch_labels = None
depends_on = None

_OLD = 20
_NEW = 32

_COLUMNS = (
    ("transactions_wells_fargo", "symbol"),
    ("transactions_interactive_brokers", "symbol"),
    ("transactions_interactive_brokers", "underlying_symbol"),
    ("transactions_altoira", "symbol"),
    ("transactions_kubera", "symbol"),
    ("ibkr_open_positions", "symbol"),
)


_VIEW = "v_ibkr_position_reconciliation"
_VIEW_MIGRATION = "32b7a96122d0_ibkr_open_positions.py"


def _view_sql() -> str:
    """Return the view's CREATE statement from the migration that defined it."""
    path = Path(__file__).with_name(_VIEW_MIGRATION)
    spec = importlib.util.spec_from_file_location("_ibkr_position_view", path)
    if spec is None or spec.loader is None:
        msg = f"cannot load {path} to recreate {_VIEW}"
        raise RuntimeError(msg)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return str(module._VIEW_SQL)  # noqa: SLF001  -- reuse the one definition


def _retype(length: int, existing: int) -> None:
    # #ASSUME (data integrity): _VIEW is the only view that reads a column
    # retyped here. PostgreSQL refuses ALTER TYPE on a column a view uses, so a
    # second dependent view would stop this migration with an error (and roll
    # it back).
    # #VERIFY: tests/integration/test_alembic_postgres.py runs the upgrade and
    # downgrade on a real database.
    op.execute(f"DROP VIEW IF EXISTS {_VIEW}")
    for table, column in _COLUMNS:
        op.alter_column(
            table,
            column,
            existing_type=sa.String(existing),
            type_=sa.String(length),
            existing_nullable=True,
        )
    op.execute(_view_sql())


def upgrade() -> None:
    _retype(_NEW, _OLD)


def downgrade() -> None:
    # #EDGE (data integrity): shortening fails, and the transaction rolls back,
    # if any stored symbol is longer than 20 characters (an option symbol).
    # #VERIFY: delete or shorten those rows deliberately, then re-run.
    _retype(_OLD, _NEW)
