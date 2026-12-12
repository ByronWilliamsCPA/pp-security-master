"""CLI error handling for malformed Flex files (found by the real-database run).

A file that is not well-formed XML, or a positions file with an unusable
attribute, must stop the command with a short message and exit code 1, never a
traceback. The nightly job runs these commands unattended, so the message is
what an operator reads in the unit log.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from click.testing import CliRunner

from security_master.cli import app

if TYPE_CHECKING:
    from pathlib import Path

    from click.testing import Result

pytestmark = [
    pytest.mark.unit,
    pytest.mark.storage,
    pytest.mark.filterwarnings(
        "ignore:Dialect sqlite.+does .not. support Decimal objects natively"
        ":sqlalchemy.exc.SAWarning",
    ),
]

_NOT_XML = "<FlexQueryResponse><broken\n"

# conid is required for the snapshot idempotency key, so this record is invalid.
_POSITION_WITHOUT_CONID = """<?xml version="1.0"?>
<FlexQueryResponse><FlexStatements><FlexStatement>
  <OpenPositions>
    <OpenPosition accountId="U9990001" symbol="AAA" description="ONE"
        position="1" positionValue="1.00" currency="USD" reportDate="20261211"/>
  </OpenPositions>
</FlexStatement></FlexStatements></FlexQueryResponse>
"""


def _run(command: str, path: Path, url: str) -> Result:
    return CliRunner().invoke(
        app, [command, str(path), "--database-url", url, "--create-schema"]
    )


def _assert_clean_failure(result: Result) -> None:
    assert result.exit_code == 1
    # A click.ClickException exits through SystemExit; a leaked parser error
    # would surface here as ParseError / ValueError instead.
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert "nothing was saved" in result.output
    assert "Traceback" not in result.output


@pytest.mark.parametrize("command", ["import-broker", "reconcile-positions"])
def test_not_well_formed_xml_is_reported_cleanly(command: str, tmp_path: Path) -> None:
    bad = tmp_path / "bad.xml"
    bad.write_text(_NOT_XML, encoding="utf-8")
    _assert_clean_failure(_run(command, bad, f"sqlite:///{tmp_path / 'db.sqlite'}"))


def test_reconcile_positions_reports_an_unusable_record_cleanly(
    tmp_path: Path,
) -> None:
    bad = tmp_path / "positions.xml"
    bad.write_text(_POSITION_WITHOUT_CONID, encoding="utf-8")
    result = _run("reconcile-positions", bad, f"sqlite:///{tmp_path / 'db.sqlite'}")
    _assert_clean_failure(result)
    assert "conid" in result.output
