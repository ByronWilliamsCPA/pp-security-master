# Account balances: first run against a real PostgreSQL 17 (2026-12-12)

The account balances feature (ADR-017: `account_balances`, `pp-master balance set|list`, the IBKR Flex
CashReport import, `nightly-totals`, the reader role scripts, and the systemd examples) had only ever run
against SQLite and mocks. Eleven tests were skipped because no PostgreSQL was reachable, so no migration had
run on a real server. This page records the first run on one.

Every account, balance, entity id and file in this run is synthetic (`U999000x` accounts, made-up values).
No live host and no real database was contacted. Throwaway passwords were typed or passed through the
environment only; none is written here or in the repository.

## Environment

| Item | Value |
| --- | --- |
| Server | PostgreSQL 17.12 (Ubuntu 17.12-1.pgdg24.04+1), from the PGDG apt repository |
| Host OS | Ubuntu 24.04.5, sandbox container |
| Python | 3.13.18 (the project allows `>=3.11`; CI's 3.12 was not used) |
| Libraries | Alembic 1.20.1, SQLAlchemy 2.0.59, psycopg2 2.9.13 |
| systemd tools | systemd-analyze 255 (no systemd running as PID 1) |
| Cluster | Data directory `/var/tmp/pp17`, port 54417, `127.0.0.1` only, `scram-sha-256` for every login |

How the server was obtained: the PGDG signing key was fetched over the allowed proxy and its fingerprint
checked against the published PostgreSQL one (`B97B0AFC...ACCC4CF8`), then `apt-get install postgresql-17`
with `create_main_cluster = false` so no default cluster was made. The cluster was created with `initdb` and run
as the `postgres` OS user. The data directory is not in the scratchpad because `/tmp/claude-0` is mode `0700`
for root, so the `postgres` user cannot traverse it. Only processes started for this run were stopped.

## 1. Migrations

```text
alembic upgrade head        8 migrations applied, b8828ce648a2 (baseline) ... a1c4e7b90d21 (account balances)
alembic check               No new upgrade operations detected.
alembic downgrade base      all 8 reverted; only alembic_version is left in public
alembic upgrade head        8 applied again; alembic check clean
```

Result: the original eight migrations run from an empty database, downgrade to base and upgrade again, and the
result matches the ORM models (`alembic check` compares types and server defaults).

`account_balances` as created: `numeric(18,2)` value, `timestamptz` `entered_at`, unique
`(account_key, as_of)`, three check constraints (`pp:` key prefix, category list, three-letter currency) and
three indexes. `ibkr_cash_report` has its unique `(account_number, report_date, currency)` constraint.

Downgrade guard (`a1c4e7b90d21`) with one manual mark present:

- Online `alembic downgrade -1`: refused with "account_balances holds 1 row(s) that cannot be regenerated";
  `alembic current` still shows the head and the table is intact.
- Offline `alembic downgrade a1c4e7b90d21:c5f2d80b6e37 --sql` fed to `psql`: the `DO` block raised the same error
  before `DROP TABLE`.

Also found here: a migration-managed view, `v_ibkr_position_reconciliation` (from `32b7a96122d0`), reads
`ibkr_open_positions.symbol`. That mattered for the defect fix in the next section.

`schema_exports/` was compared as well: it describes only five legacy tables and has no
`account_balances`, `ibkr_cash_report` or any of the other 22 tables. It is hand-written text, not generated
from the models, and is stale (documentation drift, not changed here).

## 2. Test suite

| Run | Result |
| --- | --- |
| Before, no database | 567 passed, 11 skipped |
| Before, database reachable (`PPSM_TEST_DATABASE_URL` plus `POSTGRES_*`) | 578 passed, 0 skipped |
| After this change, superuser test URL | 595 passed, 0 skipped (17 new tests) |

The 11 formerly skipped tests, all passing now: `test_postgresql_connection.py` (3),
`test_export_view_fed.py` (1), `test_ibkr_flex_import.py` (3), `test_pp_xml_roundtrip.py` (2) and
`tests/test_db_connection.py` (2). None needed a change to run. The environment needed
`PPSM_TEST_DATABASE_URL` pointing at a database whose name contains `test` (the destructive-drop guard in
`test_export_view_fed.py`), and the `POSTGRES_HOST|PORT|USER|DB|PASSWORD` variables for the two connection-only
modules, because the autouse fixture overwrites `DATABASE_URL` with a `localhost:5432` value.

The reader-role tests need a superuser; with a plain `CREATEDB` role they skip.

## 3. End-to-end flow on the migrated database

Synthetic inputs, written outside the repository: an activity Flex file with `CashReportCurrency` rows, an
`OpenPosition` file, and a registry seed. Positions are chosen so a float sum would be wrong
(`0.10 + 0.20 + 1234567.890123`) and so the half-cent rounding is visible.

| Account | Positions | USD cash | Exact sum | Written |
| --- | --- | --- | --- | --- |
| `pp:ibkr:0001` | 0.10, 0.20, 1234567.890123 | 0.005 | 1234568.195123 | `1234568.20` |
| `pp:ibkr:0002` | 2000.004999 | 100.10 (EUR row is 0) | 2100.104999 | `2100.10` |
| `U9990003` (not in registry) | 77.77 | 5.00 | n/a | withheld, `unmapped` |
| `pp:ibkr:0004` (registered, no rows) | none | none | n/a | withheld, `no_rows_on_report_date` |

Commands (database settings from `DB_*`, registry from `PP_ACCOUNT_REGISTRY_PATH`):

```text
pp-master import-broker --institution ibkr activity_cash.xml
  Imported 0 trade(s), ... 4 cash report row(s) ... (the BASE_SUMMARY row is dropped)
pp-master reconcile-positions positions.xml
  Imported 5 snapshot row(s) (skipped 0 existing) ...   (every row REPORTED_ONLY: no trades loaded)
pp-master nightly-totals
  WARNING balance rejected: account=pp:ibkr:0002 reason=non_usd_row ... USD only, not converted
  WARNING balance rejected: account=pp:ibkr:0003 reason=unmapped ...
  WARNING balance rejected: account=pp:ibkr:0004 reason=no_rows_on_report_date ...
  Report date 2026-12-11: wrote 2, updated 0, withheld 2 account(s).        exit 1
```

Results:

- Totals are cent-exact and round half up once, at the end: `1234568.20` and `2100.10`. The database holds
  `numeric(18,2)` and `balance list --format json` returns the values as strings.
- The unmapped IBKR account has no row written and is logged by its derived key only; the registered account with
  no data is withheld. The command exits 1 with 2 withheld, as documented.
- The zero-valued EUR cash row is logged and dropped without withholding the account.
- A second `nightly-totals` run reports `wrote 0, updated 2` (idempotent).
- `balance set --account pp:bank:0003 --value -12.30 --as-of 2026-12-10 --note ... --entered-by ...` stored a
  manual mark; a second `set` for the same account and date was refused ("pass --replace"), `--replace` overwrote
  it; a mark on an IBKR account and date that already has a total was refused; an unmapped key, `1e3` as a value
  and a future date were refused with short messages; `entered-by` of 100 characters and a 500-character note
  were stored, 101 and 501 were refused by the application before reaching the database; the largest value
  `numeric(18,2)` holds (`9999999999999999.99`) was accepted.
- `balance list --format json` listed all four registry accounts; the registered account with no balance shows
  null fields. `entered_at` is stored with a time zone (UTC).

## 4. Reader role

`balances_reader_group.sql` ran twice as a superuser (idempotent). `balances_reader_login.sql` ran once with
`-v login_role=synthetic_reader`; the `\password` prompt was answered through a pseudo-terminal with a throwaway
value, and the server stored a `SCRAM-SHA-256` verifier. Resulting role: `LOGIN`, not superuser, no `CREATEDB`
or `CREATEROLE`, connection limit 5, `default_transaction_read_only=on`, member of `balances_reader` only.
`\dp account_balances` shows `balances_reader=r`.

Connected as that role over TCP (`scram-sha-256`):

| Attempt | Result |
| --- | --- |
| `SELECT ... FROM account_balances` | returns the 3 synthetic rows |
| `SELECT` on `transactions_interactive_brokers`, `ibkr_open_positions`, `ibkr_cash_report`, `alembic_version`, `clients` | permission denied |
| a table created later in `public`, and a table in another schema | permission denied (no default privileges; no schema `USAGE`) |
| `INSERT`, `UPDATE`, `DELETE`, `TRUNCATE` on `account_balances` with the read-only default switched off | permission denied (privilege, not the default) |
| `nextval('account_balances_id_seq')` | permission denied |
| `CREATE TABLE public.x`, `ALTER TABLE`, `DROP TABLE account_balances` | denied (not owner / no `CREATE` on `public`) |
| `CREATE SCHEMA evil` | permission denied for the database |
| `information_schema.tables` in `public` | only `account_balances` |
| `pg_authid`, `pg_read_file('/etc/passwd')` | permission denied |
| 6 sessions held open by the same login (limit 5) | the next connection was refused: too many connections for the role |
| wrong password | authentication failed |

Two things the scripts do not prevent, both PostgreSQL defaults granted to `PUBLIC`:

1. The reader can `CREATE TEMP TABLE` (it succeeded). This is session-local. The reader access page claimed
   "no write privilege of any kind"; it now states the exception and the `REVOKE TEMP` that removes it.
2. The reader can connect to other databases on the cluster, where it sees no table without a grant (checked
   against `test_db`: permission denied on its tables).

The grants are also covered by new automated tests (section 6).

## 5. systemd examples

- `systemd-analyze verify pp-master-nightly.service pp-master-nightly.timer`: no output, exit 0.
- `systemd-analyze calendar "*-*-* 00:30:00 America/Los_Angeles"` parses (next elapse 08:30 UTC in December).
- systemd was not running, so the unit could not be started. Its `ExecStart` was extracted from the file
  (line continuations joined, `$$` turned into `$`, the install path replaced with this checkout's virtualenv) and
  run with `bash -c` against a fresh migrated database, with the `DB_*`, `PP_ACCOUNT_REGISTRY_PATH` and
  `PP_FLEX_*` variables set in the shell:

| Case | Observed |
| --- | --- |
| Clean synthetic files, registry matches | import-broker, reconcile-positions, nightly-totals ran in that order; `wrote 2, updated 0, withheld 0`; exit 0 |
| Same files again | `skipped 3 existing`, `skipped 4 existing`, `wrote 0, updated 2`; exit 0 |
| Activity file older than 24 hours | exit 1 before any command ran |
| Activity file not well-formed XML | `import-broker` failed (exit 1) and the later two did not run (`set -e`); this case printed a traceback, defect 2 below |
| Files with an unmapped and an absent account | nightly-totals exit 1, so the unit would be marked failed |

## 6. Defects found

| # | Defect | Found by | Fix |
| --- | --- | --- | --- |
| 1 | An option symbol (OCC format, 21 characters) overflowed `VARCHAR(20)`. `reconcile-positions` and `import-broker` aborted with `StringDataRightTruncation`, which stops the nightly chain and so the totals. SQLite ignores the length, so the suite could not see it. | Edge probe in the real-database run | Migration `e7b3d41c9a52` widens `symbol` to 32 on the four institution transaction tables and `ibkr_open_positions`, and `underlying_symbol` on the IBKR table; model updated |
| 2 | A positions or activity file that is not well-formed XML (`ParseError`), and a positions file with an unusable record (`reconcile-positions` had no handler at all), ended in a Python traceback instead of the "nothing was saved" message. | Running the systemd command with a malformed file | `import-broker` and `reconcile-positions` now catch `ValueError` and `ParseError` and raise a `ClickException` |
| 3 | The reader page overstated the isolation (temp tables, other databases). | Reader checks | Documentation corrected |

For each of defects 1 and 2 a test was written first and seen to fail, then the fix made it pass:
`tests/integration/test_ibkr_symbol_width_postgres.py` (fails with the truncation error before the fix) and
`tests/unit/test_cli_malformed_flex.py` (3 failures before the fix).

The migration drops `v_ibkr_position_reconciliation` before retyping the column (PostgreSQL refuses `ALTER TYPE`
on a column a view uses; the first attempt failed with exactly that) and recreates it from the SQL in
`32b7a96122d0`. A downgrade with a stored 21-character symbol fails and rolls back, with the view intact.

New permanent tests that need a real server (they skip without one):

- `tests/integration/database/test_alembic_postgres.py`: upgrade to head, `alembic check`, downgrade to base,
  upgrade again, and the manual-mark downgrade guard, in a scratch database, with Alembic in a subprocess.
- `tests/integration/database/test_balances_reader_postgres.py`: runs the real group script and the login template
  (minus the `\password` line) as a superuser, then proves the reader can read `account_balances` and is refused
  the cases in the table above. Needs a superuser.
- `tests/integration/database/conftest.py`: the shared scratch-database fixture.

## 7. Not done, or not proven

- Not run: the real Unraid PostgreSQL (version, `pg_hba.conf`, locale, extensions), as instructed.
- TLS for the reader (`hostssl`, `sslmode=verify-full`) was not tested; the server had no TLS configured.
- The inputs are hand-built. The assumption in `ibkr_totals.py` that the CashReport `toDate` equals the
  OpenPosition `reportDate` on the same statement is still unchecked against a real export pair.
- The unit was never started by systemd: `User=`, `EnvironmentFile=`, `ProtectSystem=strict`, `PrivateTmp`,
  `TimeoutStartSec` and the timer firing at 00:30 Pacific are unproven. Only syntax verification and a shell run of
  the command line were done.
- `transactions_consolidated.symbol` is still `VARCHAR(20)`: the reporting views read it and need a migration
  that drops and recreates them. An option trade that is normalized into that table may still overflow. This was
  found by inspection and not demonstrated.
- Other narrow columns were not probed (for example a position value outside `numeric(18,6)`, or an ISIN or
  CUSIP longer than its column): they would fail on PostgreSQL the same way a long symbol did.
- Two simultaneous writers for the same account and date were not run against PostgreSQL.
- The suite ran on Python 3.13; the project's CI uses 3.12.
- `schema_exports/` remains stale.
- Without a database URL the new integration tests skip, so CI's `postgres:17` job is what keeps them honest;
  that job was not run here.

## Reproduce

```bash
# PostgreSQL 17 as a normal user on a private port, then, from the repository root:
export DATABASE_URL='postgresql+psycopg2://<owner>:<password>@127.0.0.1:<port>/<empty database>'
uv run alembic upgrade head && uv run alembic check
export PPSM_TEST_DATABASE_URL='postgresql+psycopg2://<superuser>:<password>@127.0.0.1:<port>/test_db'
uv run pytest
```

## Change History

| Version | Date | Author | Changes |
| --- | --- | --- | --- |
| 1.0 | 2026-12-12 | Claude | First real-database run and findings |
